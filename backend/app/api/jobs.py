"""FastAPI routes for job listing, source filtering, and job detail inspection."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from backend.app.core.database import get_db_session
from backend.app.models.job import Job, JobSource, JobSourceLink
from backend.app.schemas.job import (
    JobDetailResponse,
    JobListItem,
    JobListResponse,
    LinkedSourceItem,
)
from backend.app.services.apply_channels import extract_apply_channels
from backend.app.services.freshness import (
    compute_staleness_fields,
    effective_published_at_expr,
    ensure_utc,
    resolve_effective_published_at,
    utc_cutoff_for_days,
)
from backend.app.services.recommender import expand_category_filter

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("", response_model=JobListResponse)
async def list_jobs(
    page: int = Query(default=1, ge=1, description="Page number (1-indexed)"),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page"),
    source_platform: str | None = Query(
        default=None, description="Filter by source platform (e.g. swu_cqbys, v2ex_jobs)"
    ),
    source_type: str | None = Query(
        default=None,
        description="Filter by source_type (single_job, campus_announcement)",
    ),
    category: str | None = Query(
        default=None,
        description="Filter by all-major job category code (supports legacy aliases)",
    ),
    keyword: str | None = Query(
        default=None, description="Optional title substring filter"
    ),
    published_within_days: int | None = Query(
        default=None,
        ge=1,
        description="Only return jobs whose effective published_at is within the last N days (UTC); excludes null published_at",
    ),
    db: AsyncSession = Depends(get_db_session),
) -> JobListResponse:
    stmt = select(Job).where(Job.is_active.is_(True))

    if source_type:
        stmt = stmt.where(Job.source_type == source_type)

    if category and category.strip():
        stmt = stmt.where(Job.category.in_(expand_category_filter(category.strip())))

    if keyword and keyword.strip():
        stmt = stmt.where(Job.title.ilike(f"%{keyword.strip()}%"))

    if source_platform:
        exists_subq = (
            select(JobSourceLink.job_id)
            .join(JobSource, JobSource.id == JobSourceLink.source_id)
            .where(
                JobSourceLink.job_id == Job.id,
                JobSource.source_platform == source_platform,
            )
            .exists()
        )
        stmt = stmt.where(exists_subq)

    eff_pub_expr = effective_published_at_expr()
    if published_within_days is not None:
        cutoff_utc = utc_cutoff_for_days(published_within_days)
        # The comparison already excludes NULL; evaluate the correlated MAX only once here.
        stmt = stmt.where(eff_pub_expr >= cutoff_utc)

    # Platform filtering uses EXISTS, so the outer query still has one row per job.
    count_stmt = stmt.with_only_columns(func.count(), maintain_column_froms=True)
    total = (await db.execute(count_stmt)).scalar_one()

    paged_stmt = (
        stmt.options(
            load_only(
                Job.id,
                Job.title,
                Job.company_name,
                Job.city,
                Job.category,
                Job.source_type,
                Job.extraction_status,
                Job.salary_raw,
                Job.published_at,
                Job.created_at,
                raiseload=True,
            ),
            selectinload(Job.source_links)
            .joinedload(JobSourceLink.source)
            .load_only(
                JobSource.source_platform, JobSource.url, JobSource.published_at, raiseload=True
            ),
        )
        .order_by(eff_pub_expr.desc().nullslast(), Job.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = (await db.execute(paged_stmt)).scalars().all()

    items: list[JobListItem] = []
    for job in rows:
        ordered_links = sorted(
            job.source_links, key=lambda lnk: (not lnk.is_primary, lnk.created_at)
        )
        platforms: list[str] = []
        primary_url: str | None = None
        for lnk in ordered_links:
            if lnk.source:
                if primary_url is None:
                    primary_url = lnk.source.url
                if lnk.source.source_platform not in platforms:
                    platforms.append(lnk.source.source_platform)

        eff_pub = resolve_effective_published_at(job)
        pub_utc, days_since, is_stale = compute_staleness_fields(eff_pub)

        items.append(
            JobListItem(
                id=job.id,
                title=job.title,
                company_name=job.company_name,
                city=job.city,
                category=job.category,
                source_type=job.source_type,
                extraction_status=job.extraction_status,
                salary_raw=job.salary_raw,
                published_at=pub_utc,
                days_since_published=days_since,
                is_potentially_stale=is_stale,
                created_at=job.created_at,
                source_platforms=platforms,
                primary_source_url=primary_url,
            )
        )

    return JobListResponse(
        total=total,
        page=page,
        page_size=page_size,
        items=items,
    )


@router.get("/{job_id}", response_model=JobDetailResponse)
async def get_job_detail(
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db_session),
) -> JobDetailResponse:
    stmt = (
        select(Job)
        .where(Job.id == job_id)
        .options(selectinload(Job.source_links).selectinload(JobSourceLink.source))
    )
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    ordered_links = sorted(
        job.source_links, key=lambda lnk: (not lnk.is_primary, lnk.created_at)
    )
    sources = [
        LinkedSourceItem(
            source_id=lnk.source.id,
            source_platform=lnk.source.source_platform,
            source_channel=lnk.source.source_channel,
            external_job_id=lnk.source.external_job_id,
            url=lnk.source.url,
            raw_title=lnk.source.raw_title,
            content_hash=lnk.source.content_hash,
            published_at=ensure_utc(lnk.source.published_at),
            fetched_at=lnk.source.fetched_at,
            is_primary=lnk.is_primary,
        )
        for lnk in ordered_links
        if lnk.source is not None
    ]

    eff_pub = resolve_effective_published_at(job)
    pub_utc, days_since, is_stale = compute_staleness_fields(eff_pub)
    apply_channels = extract_apply_channels(
        description_clean=job.description_clean,
        description_chunks=job.description_chunks,
        source_urls=[s.url for s in sources],
    )

    return JobDetailResponse(
        id=job.id,
        title=job.title,
        company_name=job.company_name,
        city=job.city,
        category=job.category,
        source_type=job.source_type,
        extraction_status=job.extraction_status,
        employment_type=job.employment_type,
        degree_requirement=job.degree_requirement,
        recruitment_batch=job.recruitment_batch,
        graduation_cohort=job.graduation_cohort,
        salary_raw=job.salary_raw,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        description_clean=job.description_clean,
        description_chunks=job.description_chunks,
        published_at=pub_utc,
        days_since_published=days_since,
        is_potentially_stale=is_stale,
        created_at=job.created_at,
        updated_at=job.updated_at,
        sources=sources,
        apply_channels=apply_channels,
    )
