"""System metadata and source sync waterline endpoints (strict COUNT(DISTINCT jobs.id))."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.database import get_db_session
from backend.app.models.job import Job, JobSource, JobSourceLink, SourceCheckpoint
from backend.app.models.skill import JobSkill
from backend.app.schemas.meta import (
    CategoryWaterlineItem,
    SourceWaterlineItem,
    SourceWaterlineResponse,
)

router = APIRouter(prefix="/api/meta", tags=["meta"])

REPO_ROOT = Path(__file__).resolve().parents[3]
SOURCE_WEIGHTS_PATH = REPO_ROOT / "config" / "source_weights.json"
SKILL_TAXONOMY_PATH = REPO_ROOT / "config" / "skill_taxonomy.json"


def _load_source_labels() -> dict[str, str]:
    if not SOURCE_WEIGHTS_PATH.exists():
        return {}
    try:
        data = json.loads(SOURCE_WEIGHTS_PATH.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in (data.get("source_labels") or {}).items()}
    except Exception:  # noqa: BLE001
        return {}


def _load_taxonomy_categories() -> tuple[list[tuple[str, str]], dict[str, str]]:
    if not SKILL_TAXONOMY_PATH.exists():
        return [], {}
    try:
        data = json.loads(SKILL_TAXONOMY_PATH.read_text(encoding="utf-8"))
        ordered: list[tuple[str, str]] = []
        alias_to_code: dict[str, str] = {}
        for cat in data.get("categories") or []:
            code = str(cat.get("code") or "").strip()
            label = str(cat.get("label") or code).strip()
            if not code:
                continue
            ordered.append((code, label))
            alias_to_code[code.lower()] = code
            for alias in cat.get("aliases") or []:
                alias_to_code[str(alias).strip().lower()] = code
        return ordered, alias_to_code
    except Exception:  # noqa: BLE001
        return [], {}


@router.get("/waterline", response_model=SourceWaterlineResponse)
async def get_source_waterline(
    db: AsyncSession = Depends(get_db_session),
) -> SourceWaterlineResponse:
    """Return channel sync waterlines, distinct active job counts, and dynamic categories.

    Anti-inflation rule: ALL job counts involving joins across `job_source_links` or
    `job_skills` MUST use `COUNT(DISTINCT jobs.id)`.
    """
    total_active = (
        await db.execute(
            select(func.count(func.distinct(Job.id)))
            .select_from(Job)
            .outerjoin(JobSourceLink, JobSourceLink.job_id == Job.id)
            .outerjoin(JobSkill, JobSkill.job_id == Job.id)
            .where(Job.is_active.is_(True))
        )
    ).scalar_one()

    per_platform_rows = (
        await db.execute(
            select(
                JobSource.source_platform,
                func.count(func.distinct(Job.id)).label("job_count"),
            )
            .select_from(Job)
            .join(JobSourceLink, JobSourceLink.job_id == Job.id)
            .join(JobSource, JobSource.id == JobSourceLink.source_id)
            .outerjoin(JobSkill, JobSkill.job_id == Job.id)
            .where(Job.is_active.is_(True))
            .group_by(JobSource.source_platform)
        )
    ).all()
    count_by_platform: dict[str, int] = {
        str(platform): int(cnt) for platform, cnt in per_platform_rows
    }

    checkpoints = (
        await db.execute(
            select(SourceCheckpoint).order_by(
                SourceCheckpoint.source_name.asc(),
                SourceCheckpoint.channel.asc(),
            )
        )
    ).scalars().all()

    labels = _load_source_labels()
    sources: list[SourceWaterlineItem] = []
    seen_platforms: set[str] = set()
    for cp in checkpoints:
        seen_platforms.add(cp.source_name)
        sources.append(
            SourceWaterlineItem(
                source_name=cp.source_name,
                display_name=labels.get(cp.source_name, cp.source_name),
                channel=cp.channel,
                endpoint_url=cp.endpoint_url,
                last_success_at=cp.last_success_at,
                last_run_at=cp.last_run_at,
                last_published_at=cp.last_published_at,
                last_status=cp.last_status,
                active_job_count=count_by_platform.get(cp.source_name, 0),
            )
        )

    # Include active platforms present in job_sources even if no checkpoint row exists yet
    for platform, cnt in sorted(count_by_platform.items()):
        if platform in seen_platforms:
            continue
        sources.append(
            SourceWaterlineItem(
                source_name=platform,
                display_name=labels.get(platform, platform),
                channel="default",
                endpoint_url="",
                active_job_count=cnt,
            )
        )

    # Dynamic all-major category breakdown (folding legacy CS/general codes cleanly)
    cat_order, alias_to_code = _load_taxonomy_categories()
    cat_rows = (
        await db.execute(
            select(Job.category, func.count(func.distinct(Job.id)))
            .where(Job.is_active.is_(True))
            .group_by(Job.category)
        )
    ).all()
    cat_counts: dict[str, int] = {}
    for raw_cat, cnt in cat_rows:
        if not raw_cat:
            continue
        mapped = alias_to_code.get(str(raw_cat).strip().lower(), str(raw_cat).strip())
        cat_counts[mapped] = cat_counts.get(mapped, 0) + int(cnt)

    categories = [
        CategoryWaterlineItem(
            code=code,
            label=label,
            active_job_count=cat_counts.get(code, 0),
        )
        for code, label in cat_order
    ]

    return SourceWaterlineResponse(
        total_active_jobs=int(total_active),
        sources=sources,
        categories=categories,
        generated_at=datetime.now(timezone.utc),
    )
