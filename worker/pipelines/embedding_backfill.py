"""Decoupled incremental BGE-M3 embedding backfill and coverage reporting.

Guarantees:
1. Job ingestion and embedding generation are strictly decoupled: embedding API
   outages or missing API keys NEVER drop or roll back persisted job postings.
2. Strictly incremental: jobs that already have an up-to-date embedding for the
   target `(embedding_type="full", model_name=target_model)` with identical `chunk_text`
   are skipped without invoking the model API.
3. Missing or content-changed active jobs are embedded in small batches; any failed
   batch leaves its jobs persisted in DB and listed as pending retry.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.job import Job, JobEmbedding
from backend.app.services.retriever import EmbeddingProvider

logger = logging.getLogger("jobpilot.embedding_backfill")


@dataclass(frozen=True, slots=True)
class EmbeddingCoverageStats:
    target_model: str
    eligible_active_jobs: int
    embedded_jobs: int
    missing_or_stale_jobs: int
    coverage_ratio: float


@dataclass(slots=True)
class EmbeddingBackfillReport:
    target_model: str
    eligible_active_jobs: int
    skipped_up_to_date: int
    embedded_created: int
    embedded_updated: int
    failed_count: int
    failed_job_ids: list[str] = field(default_factory=list)
    coverage_after: float = 0.0
    status: str = "ok"
    error_message: str | None = None
    prompt_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_rmb: float = 0.0
    usage_is_estimated: bool = False


def build_job_embed_text(job: Job) -> str:
    return f"{job.title or ''}\n{job.description_clean or ''}".strip()[:2000]


async def get_embedding_coverage_stats(
    db: AsyncSession,
    *,
    target_model: str = "BAAI/bge-m3",
) -> EmbeddingCoverageStats:
    eligible_jobs = (
        await db.execute(
            select(Job.id, Job.title, Job.description_clean).where(
                Job.is_active.is_(True),
                Job.extraction_status != "skipped_no_text",
            )
        )
    ).all()

    eligible_ids = [row[0] for row in eligible_jobs]
    eligible_count = len(eligible_ids)
    if eligible_count == 0:
        return EmbeddingCoverageStats(
            target_model=target_model,
            eligible_active_jobs=0,
            embedded_jobs=0,
            missing_or_stale_jobs=0,
            coverage_ratio=1.0,
        )

    existing_rows = (
        await db.execute(
            select(JobEmbedding.job_id, JobEmbedding.chunk_text).where(
                JobEmbedding.job_id.in_(eligible_ids),
                JobEmbedding.embedding_type == "full",
                JobEmbedding.model_name == target_model,
            )
        )
    ).all()
    existing_map = {row[0]: (row[1] or "") for row in existing_rows}

    up_to_date = 0
    for jid, title, desc in eligible_jobs:
        expected_text = f"{title or ''}\n{desc or ''}".strip()[:2000]
        if jid in existing_map and existing_map[jid] == expected_text:
            up_to_date += 1

    missing = eligible_count - up_to_date
    ratio = round(up_to_date / eligible_count, 4)
    return EmbeddingCoverageStats(
        target_model=target_model,
        eligible_active_jobs=eligible_count,
        embedded_jobs=up_to_date,
        missing_or_stale_jobs=missing,
        coverage_ratio=ratio,
    )


async def backfill_missing_embeddings(
    db: AsyncSession,
    *,
    embedding_provider: EmbeddingProvider | None,
    target_model: str = "BAAI/bge-m3",
    batch_size: int = 16,
    max_jobs: int | None = None,
) -> EmbeddingBackfillReport:
    """Incrementally embed active eligible jobs missing an up-to-date vector."""
    stats_before = await get_embedding_coverage_stats(db, target_model=target_model)

    if embedding_provider is None:
        return EmbeddingBackfillReport(
            target_model=target_model,
            eligible_active_jobs=stats_before.eligible_active_jobs,
            skipped_up_to_date=stats_before.embedded_jobs,
            embedded_created=0,
            embedded_updated=0,
            failed_count=stats_before.missing_or_stale_jobs,
            coverage_after=stats_before.coverage_ratio,
            status="skipped_no_provider",
            error_message="EMBEDDING_API_KEY not configured; jobs retained safely without embeddings.",
        )

    jobs = (
        await db.execute(
            select(Job)
            .where(
                Job.is_active.is_(True),
                Job.extraction_status != "skipped_no_text",
            )
            .order_by(Job.created_at.desc())
        )
    ).scalars().all()

    if not jobs:
        return EmbeddingBackfillReport(
            target_model=target_model,
            eligible_active_jobs=0,
            skipped_up_to_date=0,
            embedded_created=0,
            embedded_updated=0,
            failed_count=0,
            coverage_after=1.0,
            status="ok",
        )

    job_ids = [j.id for j in jobs]
    existing_rows = (
        await db.execute(
            select(JobEmbedding).where(
                JobEmbedding.job_id.in_(job_ids),
                JobEmbedding.embedding_type == "full",
                JobEmbedding.model_name == target_model,
            )
        )
    ).scalars().all()
    existing_by_job: dict[Any, JobEmbedding] = {e.job_id: e for e in existing_rows}

    to_process: list[tuple[Job, str, JobEmbedding | None]] = []
    skipped = 0
    for job in jobs:
        embed_text = build_job_embed_text(job)
        if not embed_text:
            continue
        existing = existing_by_job.get(job.id)
        if existing is not None and (existing.chunk_text or "") == embed_text:
            skipped += 1
            continue
        to_process.append((job, embed_text, existing))

    if max_jobs is not None and max_jobs >= 0:
        to_process = to_process[:max_jobs]

    created = 0
    updated = 0
    failed_ids: list[str] = []
    last_err: str | None = None
    step = max(1, batch_size)

    for idx in range(0, len(to_process), step):
        batch = to_process[idx : idx + step]
        texts = [item[1] for item in batch]
        try:
            vectors = embedding_provider.embed_texts(texts)
            if len(vectors) != len(batch):
                raise ValueError(
                    f"Embedding provider returned {len(vectors)} vectors for {len(batch)} inputs"
                )
            for (job, embed_text, existing), vec in zip(batch, vectors):
                if existing is None:
                    db.add(
                        JobEmbedding(
                            job_id=job.id,
                            embedding_type="full",
                            chunk_id="full",
                            chunk_text=embed_text,
                            model_name=target_model,
                            embedding=vec,
                        )
                    )
                    created += 1
                else:
                    existing.chunk_text = embed_text
                    existing.embedding = vec
                    updated += 1
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            last_err = f"{type(exc).__name__}: {str(exc)[:160]}"
            logger.warning("Embedding backfill batch %d failed: %s", idx // step, last_err)
            failed_ids.extend(str(item[0].id) for item in batch)

    stats_after = await get_embedding_coverage_stats(db, target_model=target_model)
    status = "ok" if not failed_ids else ("partial_failed" if (created + updated) > 0 else "failed")

    prompt_tokens = 0
    total_tokens = 0
    usage_is_estimated = False
    estimated_cost_rmb = 0.0
    metrics = getattr(embedding_provider, "metrics", None)
    if metrics is not None:
        prompt_tokens = int(getattr(metrics, "prompt_tokens", 0) or 0)
        total_tokens = int(getattr(metrics, "total_tokens", 0) or 0)
        usage_is_estimated = bool(getattr(metrics, "usage_is_estimated", False))
        try:
            from backend.app.services.embedding_client import build_model_spec

            unit_price = float(build_model_spec(target_model).price_per_m_tokens_rmb or 0.0)
            estimated_cost_rmb = round((total_tokens / 1_000_000.0) * unit_price, 6)
        except Exception:  # noqa: BLE001
            estimated_cost_rmb = 0.0

    return EmbeddingBackfillReport(
        target_model=target_model,
        eligible_active_jobs=stats_after.eligible_active_jobs,
        skipped_up_to_date=skipped,
        embedded_created=created,
        embedded_updated=updated,
        failed_count=len(failed_ids),
        failed_job_ids=failed_ids,
        coverage_after=stats_after.coverage_ratio,
        status=status,
        error_message=last_err,
        prompt_tokens=prompt_tokens,
        total_tokens=total_tokens,
        estimated_cost_rmb=estimated_cost_rmb,
        usage_is_estimated=usage_is_estimated,
    )


def _cli_main() -> int:
    import argparse
    import asyncio
    import dataclasses
    import json

    from backend.app.core.config import get_settings
    from backend.app.core.database import AsyncSessionLocal

    parser = argparse.ArgumentParser(
        description="Incremental BGE-M3 embedding backfill for active RoleLens jobs"
    )
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--max-jobs", type=int, default=None)
    parser.add_argument("--stats-only", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    target_model = settings.embedding_model

    async def _run() -> dict[str, Any]:
        async with AsyncSessionLocal() as db:
            if args.stats_only:
                st = await get_embedding_coverage_stats(db, target_model=target_model)
                return dataclasses.asdict(st)

            emb_provider: EmbeddingProvider | None = None
            if settings.embedding_api_key and "your_" not in settings.embedding_api_key:
                from backend.app.services.embedding_client import (
                    UnifiedEmbeddingClient,
                    build_model_spec,
                )

                spec = build_model_spec(target_model)
                emb_provider = UnifiedEmbeddingClient.from_spec(
                    spec,
                    api_key=settings.embedding_api_key,
                    base_url=settings.embedding_base_url,
                    timeout_seconds=45.0,
                    batch_size=args.batch_size,
                )
            rep = await backfill_missing_embeddings(
                db,
                embedding_provider=emb_provider,
                target_model=target_model,
                batch_size=args.batch_size,
                max_jobs=args.max_jobs,
            )
            return dataclasses.asdict(rep)

    out = asyncio.run(_run())
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
