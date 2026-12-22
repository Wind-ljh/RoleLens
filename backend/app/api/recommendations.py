"""Recommendation, dual-sided match evidence, feedback, and favorites API routes."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import delete, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.auth import get_current_user
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.job import Job, JobSourceLink, JobVersion
from backend.app.models.recommendation import UserFeedback
from backend.app.models.resume import Resume
from backend.app.models.user import UserProfile
from backend.app.schemas.recommendation import (
    FavoriteJobItem,
    FavoritesResponse,
    FeedbackRequest,
    FeedbackResponse,
    MatchEvidenceDetail,
    RecommendationRequest,
    RecommendationResponse,
)
from backend.app.services.analytics_service import record_ai_usage_safe
from backend.app.services.recommender import RecommendationService
from backend.app.services.reranker import RerankerProvider, SiliconFlowRerankerProvider
from backend.app.services.retriever import (
    BM25IndexManager,
    EmbeddingProvider,
    get_bm25_manager,
)

router = APIRouter(prefix="/api", tags=["recommendations"])


def get_reranker_provider(
    settings: Settings = Depends(get_settings),
) -> RerankerProvider | None:
    """Injectable Reranker provider (returns None if API key unconfigured)."""
    key = settings.reranker_api_key or settings.embedding_api_key
    if (
        not key
        or key == "your_api_key_here"
        or key == "your_siliconflow_api_key_here"
    ):
        return None
    return SiliconFlowRerankerProvider(
        api_key=key,
        base_url=settings.reranker_base_url,
        model=settings.reranker_model,
        timeout_seconds=settings.reranker_timeout_seconds,
    )


async def _get_latest_job_version_id(
    db: AsyncSession, job_id: uuid.UUID
) -> uuid.UUID | None:
    stmt = (
        select(JobVersion.id)
        .join(JobSourceLink, JobSourceLink.source_id == JobVersion.source_id)
        .where(JobSourceLink.job_id == job_id)
        .order_by(desc(JobVersion.version_no), desc(JobVersion.created_at))
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


@router.post("/recommendations", response_model=RecommendationResponse)
async def create_recommendations(
    req: RecommendationRequest,
    request: Request,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    bm25_manager: BM25IndexManager = Depends(get_bm25_manager),
    reranker_provider: RerankerProvider | None = Depends(get_reranker_provider),
    embedding_provider: EmbeddingProvider | None = Depends(
        get_resume_embedding_provider
    ),
) -> RecommendationResponse:
    # Unauthenticated guest guard: NEVER invoke paid Reranker or live Embedding APIs
    # unless the request carries explicit login identity (`Authorization: Bearer` or `X-User-Id`).
    has_auth_identity = bool(
        (request.headers.get("authorization") or "").strip().lower().startswith("bearer ")
        or (request.headers.get("x-user-id") or "").strip()
    )
    eff_reranker = reranker_provider if has_auth_identity else None
    eff_embedder = embedding_provider if has_auth_identity else None

    resume = (
        await db.execute(
            select(Resume)
            .where(Resume.id == req.resume_id, Resume.user_id == user.id)
            .options(selectinload(Resume.embeddings))
        )
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(
            status_code=404, detail=f"Resume {req.resume_id} not found"
        )

    service = RecommendationService(
        db_session=db,
        bm25_manager=bm25_manager,
        reranker_provider=eff_reranker,
        embedding_provider=eff_embedder,
    )
    resp = await service.recommend(req=req, user=user, resume=resume)
    if has_auth_identity and req.offset == 0:
        await record_ai_usage_safe(
            db,
            user_id=user.user_id or user.id,
            feature="job_match",
            status="success",
            latency_ms=resp.timing_ms.total_ms,
            action_detail="recommendations",
        )
    return resp


@router.get(
    "/recommendations/{job_id}/evidence",
    response_model=MatchEvidenceDetail,
)
async def get_match_evidence(
    job_id: uuid.UUID,
    resume_id: uuid.UUID = Query(..., description="Resume UUID to compare against"),
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    bm25_manager: BM25IndexManager = Depends(get_bm25_manager),
) -> MatchEvidenceDetail:
    job = (
        await db.execute(
            select(Job)
            .where(Job.id == job_id)
            .options(
                selectinload(Job.job_skills),
                selectinload(Job.embeddings),
                selectinload(Job.source_links).selectinload(JobSourceLink.source),
            )
        )
    ).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    resume = (
        await db.execute(
            select(Resume)
            .where(Resume.id == resume_id, Resume.user_id == user.id)
            .options(selectinload(Resume.embeddings))
        )
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(status_code=404, detail=f"Resume {resume_id} not found")

    service = RecommendationService(
        db_session=db,
        bm25_manager=bm25_manager,
    )
    return service.build_match_evidence(job=job, resume=resume, user=user)


@router.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(
    req: FeedbackRequest,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> FeedbackResponse:
    job = await db.get(Job, req.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {req.job_id} not found")

    saved_version_id: uuid.UUID | None = None
    if req.action == "saved":
        saved_version_id = await _get_latest_job_version_id(db, req.job_id)

    fb = UserFeedback(
        user_id=user.id,
        job_id=req.job_id,
        action=req.action,
        reason_tags=req.reason_tags,
        saved_version_id=saved_version_id,
    )
    db.add(fb)
    await db.commit()
    return FeedbackResponse(
        id=fb.id,
        user_id=fb.user_id,
        job_id=fb.job_id,
        action=req.action,
        reason_tags=list(fb.reason_tags or []),
        saved_version_id=fb.saved_version_id,
        created_at=fb.created_at,
    )


@router.get("/favorites", response_model=FavoritesResponse)
async def list_favorites(
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> FavoritesResponse:
    rows = (
        await db.execute(
            select(UserFeedback, Job)
            .join(Job, Job.id == UserFeedback.job_id)
            .where(
                UserFeedback.user_id == user.id,
                UserFeedback.action == "saved",
            )
            .order_by(desc(UserFeedback.created_at))
        )
    ).all()

    items: list[FavoriteJobItem] = []
    seen_job_ids: set[uuid.UUID] = set()
    for fb, job in rows:
        if job.id in seen_job_ids:
            continue
        seen_job_ids.add(job.id)
        latest_vid = await _get_latest_job_version_id(db, job.id)
        version_changed = bool(
            fb.saved_version_id is not None
            and latest_vid is not None
            and fb.saved_version_id != latest_vid
        )
        items.append(
            FavoriteJobItem(
                feedback_id=fb.id,
                job_id=job.id,
                title=job.title,
                company_name=job.company_name,
                city=job.city,
                salary_raw=job.salary_raw,
                saved_version_id=fb.saved_version_id,
                latest_version_id=latest_vid,
                version_changed=version_changed,
                saved_at=fb.created_at,
            )
        )

    return FavoritesResponse(total=len(items), items=items)


@router.delete("/favorites/{job_id}")
async def remove_favorite(
    job_id: uuid.UUID,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """Remove a job from the current user's saved favorites (scoped strictly to user.id)."""
    res = await db.execute(
        delete(UserFeedback).where(
            UserFeedback.user_id == user.id,
            UserFeedback.job_id == job_id,
            UserFeedback.action == "saved",
        )
    )
    await db.commit()
    remaining = int(
        (
            await db.execute(
                select(func.count(func.distinct(UserFeedback.job_id))).where(
                    UserFeedback.user_id == user.id,
                    UserFeedback.action == "saved",
                )
            )
        ).scalar_one()
        or 0
    )
    return {
        "job_id": str(job_id),
        "removed": (res.rowcount or 0) > 0,
        "remaining_favorites": remaining,
    }
