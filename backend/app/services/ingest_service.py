"""Transactional idempotent batch ingestion service for POST /internal/ingest/jobs.

Mandates:
- ZERO synchronous HTML cleaning, LLM extraction, or Embedding API inference.
- Single atomic database transaction per batch:
  1) New `(source_platform, external_job_id)`: creates `job_sources`, `job_versions (v1)`,
     `jobs`, `job_source_links`, `job_skills`, `job_embeddings`.
  2) `content_hash` changed: updates `job_sources` & `jobs`, adds `job_versions (v+1)`,
     refreshes `job_skills` & `job_embeddings`.
  3) `content_hash` unchanged: skips overwriting `jobs` content & skips `job_versions`,
     refreshes `last_verified_active_at`, and idempotently upserts any new/updated
     `(job_id, embedding_type, chunk_id, model_name)` vectors (enabling seamless
     re-vectorization when migrating to `Pro/BAAI/bge-m3`).
  4) Upserts `source_checkpoints` with `last_success_at` in UTC.
- Post-commit `bm25s` refresh: triggered ONLY when `inserted > 0 or updated > 0`.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.job import (
    Job,
    JobEmbedding,
    JobSource,
    JobSourceLink,
    JobVersion,
    SourceCheckpoint,
)
from backend.app.models.skill import JobSkill, Skill
from backend.app.schemas.ingest import (
    IngestCheckpointUpdate,
    IngestEmbeddingItem,
    IngestJobRecord,
    IngestJobsBatchRequest,
    IngestJobsBatchResponse,
    IngestSkillItem,
)
from backend.app.services.rec_cache import get_rec_result_cache
from backend.app.services.retriever import BM25IndexManager


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _dedupe_embeddings(
    items: list[IngestEmbeddingItem],
) -> list[IngestEmbeddingItem]:
    """Keep last occurrence per (embedding_type, chunk_id, embedding_model) within a record."""
    deduped: dict[tuple[str, str, str], IngestEmbeddingItem] = {}
    for emb in items:
        key = (emb.embedding_type, emb.chunk_id, emb.embedding_model)
        deduped[key] = emb
    return list(deduped.values())


class IngestService:
    """Executes fast, deterministic, idempotent batch writes on the 2C2G main host."""

    def __init__(
        self,
        db_session: AsyncSession,
        bm25_manager: BM25IndexManager,
    ) -> None:
        self.db = db_session
        self.bm25_manager = bm25_manager

    async def _load_skill_lookup(self) -> dict[str, uuid.UUID]:
        rows = (await self.db.execute(select(Skill.id, Skill.canonical_name))).all()
        return {str(name).strip().lower(): sid for sid, name in rows}

    def _build_job_skill_rows(
        self,
        job_id: uuid.UUID,
        skills: list[IngestSkillItem],
        skill_lookup: dict[str, uuid.UUID],
    ) -> list[JobSkill]:
        rows: list[JobSkill] = []
        for sk in skills:
            lookup_key = (sk.canonical_skill_name or sk.raw_skill_name).strip().lower()
            rows.append(
                JobSkill(
                    job_id=job_id,
                    skill_id=skill_lookup.get(lookup_key),
                    raw_skill_name=sk.raw_skill_name,
                    requirement_type=sk.requirement_type,
                    is_required=(sk.requirement_type == "mandatory"),
                    evidence_quote=sk.evidence_quote,
                    chunk_id=sk.chunk_id,
                    start_offset=sk.start_offset,
                    end_offset=sk.end_offset,
                    verification_status=sk.verification_status,
                    verification_tier=sk.verification_tier,
                )
            )
        return rows

    async def _upsert_embeddings_for_unchanged_job(
        self,
        job_id: uuid.UUID,
        embeddings: list[IngestEmbeddingItem],
    ) -> int:
        if not embeddings:
            return 0

        existing_rows = (
            await self.db.execute(
                select(JobEmbedding).where(JobEmbedding.job_id == job_id)
            )
        ).scalars().all()
        existing_map: dict[tuple[str, str, str], JobEmbedding] = {
            (e.embedding_type, e.chunk_id, e.model_name): e for e in existing_rows
        }

        upserted_count = 0
        for emb in _dedupe_embeddings(embeddings):
            key = (emb.embedding_type, emb.chunk_id, emb.embedding_model)
            current = existing_map.get(key)
            if current is None:
                self.db.add(
                    JobEmbedding(
                        job_id=job_id,
                        embedding_type=emb.embedding_type,
                        chunk_id=emb.chunk_id,
                        chunk_text=emb.chunk_text,
                        model_name=emb.embedding_model,
                        embedding=emb.vector,
                    )
                )
                upserted_count += 1
            else:
                curr_arr = np.asarray(current.embedding, dtype=np.float32)
                new_arr = np.asarray(emb.vector, dtype=np.float32)
                if (
                    curr_arr.shape != new_arr.shape
                    or not np.allclose(curr_arr, new_arr, atol=1e-6)
                    or current.chunk_text != emb.chunk_text
                ):
                    current.embedding = emb.vector
                    current.chunk_text = emb.chunk_text
                    upserted_count += 1

        return upserted_count

    async def _get_or_create_primary_job(
        self,
        source: JobSource,
        item: IngestJobRecord,
    ) -> Job:
        link = (
            await self.db.execute(
                select(JobSourceLink)
                .where(JobSourceLink.source_id == source.id)
                .order_by(JobSourceLink.is_primary.desc(), JobSourceLink.created_at.asc())
            )
        ).scalars().first()
        if link is not None:
            job = await self.db.get(Job, link.job_id)
            if job is not None:
                return job

        job = Job(
            title=item.title,
            company_name=item.company_name,
            city=item.city,
            category=item.category,
            source_type=item.source_type,
            extraction_status=item.extraction_status,
            employment_type=item.employment_type,
            degree_requirement=item.degree_requirement,
            recruitment_batch=item.recruitment_batch,
            graduation_cohort=item.graduation_cohort,
            salary_raw=item.salary_raw,
            salary_min=item.salary_min,
            salary_max=item.salary_max,
            quality_score=item.quality_score,
            description_clean=item.description_clean,
            description_chunks=[c.model_dump() for c in item.description_chunks],
            extracted_payload=item.extracted_payload,
            is_active=True,
            published_at=item.published_at,
            last_verified_active_at=item.crawled_at,
        )
        self.db.add(job)
        await self.db.flush()
        self.db.add(
            JobSourceLink(
                job_id=job.id,
                source_id=source.id,
                is_primary=True,
            )
        )
        return job

    async def _upsert_checkpoint(
        self,
        cp: IngestCheckpointUpdate,
        now_utc: datetime,
    ) -> None:
        existing = (
            await self.db.execute(
                select(SourceCheckpoint).where(
                    SourceCheckpoint.source_name == cp.source_name,
                    SourceCheckpoint.channel == cp.channel,
                )
            )
        ).scalar_one_or_none()

        if existing is None:
            self.db.add(
                SourceCheckpoint(
                    source_name=cp.source_name,
                    channel=cp.channel,
                    endpoint_url=cp.endpoint_url,
                    etag=cp.etag,
                    last_modified=cp.last_modified,
                    last_published_at=cp.last_published_at,
                    last_run_at=now_utc,
                    last_success_at=now_utc,
                    last_status=cp.last_status,
                )
            )
            return

        existing.endpoint_url = cp.endpoint_url
        if cp.etag is not None:
            existing.etag = cp.etag
        if cp.last_modified is not None:
            existing.last_modified = cp.last_modified
        if cp.last_published_at is not None:
            prev_pub = _as_utc(existing.last_published_at)
            new_pub = _as_utc(cp.last_published_at)
            if prev_pub is None or (new_pub is not None and new_pub >= prev_pub):
                existing.last_published_at = new_pub
        existing.last_run_at = now_utc
        existing.last_success_at = now_utc
        existing.last_status = cp.last_status

    async def ingest_batch(
        self,
        batch: IngestJobsBatchRequest,
    ) -> IngestJobsBatchResponse:
        now_utc = datetime.now(timezone.utc)
        skill_lookup = await self._load_skill_lookup()

        inserted = 0
        updated = 0
        unchanged = 0
        embeddings_upserted = 0

        for item in batch.jobs:
            existing_source = (
                await self.db.execute(
                    select(JobSource).where(
                        JobSource.source_platform == item.source_platform,
                        JobSource.external_job_id == item.external_job_id,
                    )
                )
            ).scalar_one_or_none()

            if existing_source is None:
                # 1. Brand-new posting
                new_source = JobSource(
                    source_platform=item.source_platform,
                    source_channel=item.source_channel,
                    external_job_id=item.external_job_id,
                    url=item.url,
                    url_hash=item.url_hash,
                    raw_title=item.raw_title,
                    raw_content=item.raw_content,
                    raw_payload=item.raw_payload,
                    content_hash=item.content_hash,
                    published_at=item.published_at,
                    fetched_at=item.crawled_at,
                )
                self.db.add(new_source)
                await self.db.flush()

                self.db.add(
                    JobVersion(
                        source_id=new_source.id,
                        version_no=1,
                        content_hash=item.content_hash,
                        raw_title=item.raw_title,
                        raw_content=item.raw_content,
                    )
                )

                new_job = Job(
                    title=item.title,
                    company_name=item.company_name,
                    city=item.city,
                    category=item.category,
                    source_type=item.source_type,
                    extraction_status=item.extraction_status,
                    employment_type=item.employment_type,
                    degree_requirement=item.degree_requirement,
                    recruitment_batch=item.recruitment_batch,
                    graduation_cohort=item.graduation_cohort,
                    salary_raw=item.salary_raw,
                    salary_min=item.salary_min,
                    salary_max=item.salary_max,
                    quality_score=item.quality_score,
                    description_clean=item.description_clean,
                    description_chunks=[c.model_dump() for c in item.description_chunks],
                    extracted_payload=item.extracted_payload,
                    is_active=True,
                    published_at=item.published_at,
                    last_verified_active_at=item.crawled_at,
                )
                self.db.add(new_job)
                await self.db.flush()

                self.db.add(
                    JobSourceLink(
                        job_id=new_job.id,
                        source_id=new_source.id,
                        is_primary=True,
                    )
                )

                for jsk in self._build_job_skill_rows(new_job.id, item.skills, skill_lookup):
                    self.db.add(jsk)

                deduped_embs = _dedupe_embeddings(item.embeddings)
                for emb in deduped_embs:
                    self.db.add(
                        JobEmbedding(
                            job_id=new_job.id,
                            embedding_type=emb.embedding_type,
                            chunk_id=emb.chunk_id,
                            chunk_text=emb.chunk_text,
                            model_name=emb.embedding_model,
                            embedding=emb.vector,
                        )
                    )
                embeddings_upserted += len(deduped_embs)
                inserted += 1
                await self.db.flush()

            elif existing_source.content_hash != item.content_hash:
                # 2. Content changed -> bump version & refresh Job + Skills + Embeddings
                max_ver = (
                    await self.db.execute(
                        select(func.coalesce(func.max(JobVersion.version_no), 0)).where(
                            JobVersion.source_id == existing_source.id
                        )
                    )
                ).scalar_one()

                existing_source.source_channel = item.source_channel
                existing_source.url = item.url
                existing_source.url_hash = item.url_hash
                existing_source.raw_title = item.raw_title
                existing_source.raw_content = item.raw_content
                existing_source.raw_payload = item.raw_payload
                existing_source.content_hash = item.content_hash
                existing_source.published_at = item.published_at
                existing_source.fetched_at = item.crawled_at

                self.db.add(
                    JobVersion(
                        source_id=existing_source.id,
                        version_no=int(max_ver) + 1,
                        content_hash=item.content_hash,
                        raw_title=item.raw_title,
                        raw_content=item.raw_content,
                    )
                )

                job = await self._get_or_create_primary_job(existing_source, item)
                job.title = item.title
                job.company_name = item.company_name
                job.city = item.city
                job.category = item.category
                job.source_type = item.source_type
                job.extraction_status = item.extraction_status
                job.employment_type = item.employment_type
                job.degree_requirement = item.degree_requirement
                job.recruitment_batch = item.recruitment_batch
                job.graduation_cohort = item.graduation_cohort
                job.salary_raw = item.salary_raw
                job.salary_min = item.salary_min
                job.salary_max = item.salary_max
                job.quality_score = item.quality_score
                job.description_clean = item.description_clean
                job.description_chunks = [c.model_dump() for c in item.description_chunks]
                job.extracted_payload = item.extracted_payload
                job.published_at = item.published_at
                job.is_active = True
                job.last_verified_active_at = item.crawled_at

                await self.db.execute(delete(JobSkill).where(JobSkill.job_id == job.id))
                for jsk in self._build_job_skill_rows(job.id, item.skills, skill_lookup):
                    self.db.add(jsk)

                await self.db.execute(
                    delete(JobEmbedding).where(JobEmbedding.job_id == job.id)
                )
                deduped_embs = _dedupe_embeddings(item.embeddings)
                for emb in deduped_embs:
                    self.db.add(
                        JobEmbedding(
                            job_id=job.id,
                            embedding_type=emb.embedding_type,
                            chunk_id=emb.chunk_id,
                            chunk_text=emb.chunk_text,
                            model_name=emb.embedding_model,
                            embedding=emb.vector,
                        )
                    )
                embeddings_upserted += len(deduped_embs)
                updated += 1
                await self.db.flush()

            else:
                # 3. Content unchanged -> skip Job overwrite & skip JobVersion,
                #    refresh last_verified_active_at, and idempotently upsert new/missing embeddings
                job = await self._get_or_create_primary_job(existing_source, item)
                job.is_active = True
                prev_active = _as_utc(job.last_verified_active_at)
                new_active = _as_utc(item.crawled_at)
                if prev_active is None or (new_active is not None and new_active >= prev_active):
                    job.last_verified_active_at = new_active

                embeddings_upserted += await self._upsert_embeddings_for_unchanged_job(
                    job.id, item.embeddings
                )
                unchanged += 1
                await self.db.flush()

        checkpoint_updated = False
        if batch.checkpoint is not None:
            await self._upsert_checkpoint(batch.checkpoint, now_utc)
            checkpoint_updated = True

        # Commit atomic DB transaction BEFORE touching in-memory bm25s index
        await self.db.commit()

        bm25_refreshed = False
        bm25_version = self.bm25_manager.version
        if inserted > 0 or updated > 0:
            bm25_version = await self.bm25_manager.refresh_from_session(self.db)
            bm25_refreshed = True
            get_rec_result_cache().clear()

        return IngestJobsBatchResponse(
            inserted=inserted,
            updated=updated,
            unchanged=unchanged,
            embeddings_upserted=embeddings_upserted,
            checkpoint_updated=checkpoint_updated,
            bm25_refreshed=bm25_refreshed,
            bm25_index_version=bm25_version,
        )
