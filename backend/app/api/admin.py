"""Admin-only dual-track review workbench endpoints (Phase 5I).

Every endpoint in this router is strictly protected by `require_admin`.
Approvals and rejections execute inside a single atomic DB transaction using a
conditional `WHERE status = 'pending'` update so duplicate reviews return 409
and never double-award credits.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import require_admin
from backend.app.core.database import get_db_session
from backend.app.models.community import CompanyInterviewQuestion, ProductFeedback
from backend.app.models.user import User, UserProfile
from backend.app.schemas.admin import (
    AdminFeedbackItem,
    AdminFeedbackListResponse,
    AdminFeedbackReviewResponse,
    AdminInterviewItem,
    AdminInterviewListResponse,
    AdminInterviewReviewResponse,
    AdminPendingSummaryResponse,
    AdminReviewDecisionRequest,
    AdminStatusFilter,
)
from backend.app.services.freshness import ensure_utc

router = APIRouter(prefix="/api/admin", tags=["admin"])

FEEDBACK_APPROVE_CREDITS = 5
INTERVIEW_APPROVE_CREDITS = 2


async def _load_submitter_info(
    db: AsyncSession,
    profile_id: uuid.UUID | None,
) -> tuple[str | None, str | None, int]:
    if profile_id is None:
        return None, None, 0
    profile = await db.get(UserProfile, profile_id)
    if profile is None:
        return None, None, 0
    user_row = await db.get(User, profile.user_id) if profile.user_id else None
    email = user_row.email if user_row is not None else profile.email
    nickname = user_row.nickname if user_row is not None else profile.username
    return email, nickname, int(profile.credits)


@router.get("/pending-summary", response_model=AdminPendingSummaryResponse)
async def get_pending_summary(
    _admin: tuple[User, UserProfile] = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
) -> AdminPendingSummaryResponse:
    pending_fb = int(
        (
            await db.execute(
                select(func.count(ProductFeedback.id)).where(
                    ProductFeedback.status == "pending"
                )
            )
        ).scalar_one()
        or 0
    )
    pending_iq = int(
        (
            await db.execute(
                select(func.count(CompanyInterviewQuestion.id)).where(
                    CompanyInterviewQuestion.status == "pending"
                )
            )
        ).scalar_one()
        or 0
    )
    return AdminPendingSummaryResponse(
        pending_feedback_count=pending_fb,
        pending_interview_count=pending_iq,
        total_pending=pending_fb + pending_iq,
    )


@router.get("/feedbacks", response_model=AdminFeedbackListResponse)
async def list_admin_feedbacks(
    status: AdminStatusFilter = Query(default="pending"),
    _admin: tuple[User, UserProfile] = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
) -> AdminFeedbackListResponse:
    pending_count = int(
        (
            await db.execute(
                select(func.count(ProductFeedback.id)).where(
                    ProductFeedback.status == "pending"
                )
            )
        ).scalar_one()
        or 0
    )

    stmt = (
        select(ProductFeedback, UserProfile, User)
        .outerjoin(UserProfile, UserProfile.id == ProductFeedback.user_id)
        .outerjoin(User, User.id == UserProfile.user_id)
    )
    if status == "pending":
        stmt = stmt.where(ProductFeedback.status == "pending")
    elif status == "approved":
        stmt = stmt.where(ProductFeedback.status.in_(("approved", "adopted")))
    elif status == "rejected":
        stmt = stmt.where(ProductFeedback.status.in_(("rejected", "dismissed")))
    stmt = stmt.order_by(desc(ProductFeedback.created_at))

    rows = (await db.execute(stmt)).all()
    items = [
        AdminFeedbackItem(
            id=fb.id,
            user_id=fb.user_id,
            submitter_email=(u.email if u is not None else (p.email if p else None)),
            submitter_nickname=(
                u.nickname if u is not None else (p.username if p else None)
            ),
            category=fb.category,
            details=fb.details,
            want_email_followup=bool(fb.want_email_followup),
            contact_email=fb.contact_email,
            page_context=fb.page_context,
            status=fb.status,
            admin_reply=fb.admin_note,
            rewarded_credits=int(fb.credits_awarded or 0),
            reviewed_by=fb.reviewed_by,
            reviewed_at=ensure_utc(fb.reviewed_at),
            created_at=ensure_utc(fb.created_at) or fb.created_at,
        )
        for fb, p, u in rows
    ]
    return AdminFeedbackListResponse(
        total=len(items),
        pending_count=pending_count,
        items=items,
    )


@router.post(
    "/feedbacks/{feedback_id}/review",
    response_model=AdminFeedbackReviewResponse,
)
async def review_admin_feedback(
    feedback_id: uuid.UUID,
    req: AdminReviewDecisionRequest,
    admin_pair: tuple[User, UserProfile] = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
) -> AdminFeedbackReviewResponse:
    admin_user, _ = admin_pair
    fb = await db.get(ProductFeedback, feedback_id)
    if fb is None:
        raise HTTPException(status_code=404, detail="未找到对应的用户反馈记录。")

    is_approve = req.decision == "approve"
    new_status = "approved" if is_approve else "rejected"
    award = FEEDBACK_APPROVE_CREDITS if is_approve else 0
    cleaned_reply = (
        req.admin_reply.strip()
        if (req.admin_reply and req.admin_reply.strip())
        else None
    )
    now_utc = datetime.now(timezone.utc)

    res = await db.execute(
        update(ProductFeedback)
        .where(
            ProductFeedback.id == feedback_id,
            ProductFeedback.status == "pending",
        )
        .values(
            status=new_status,
            credits_awarded=award,
            admin_note=cleaned_reply,
            reviewed_by=admin_user.id,
            reviewed_at=now_utc,
        )
    )
    if (res.rowcount or 0) == 0:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="该反馈已完成审核，严禁重复审核或重复发放点数。",
        )

    if award > 0:
        await db.execute(
            update(UserProfile)
            .where(UserProfile.id == fb.user_id)
            .values(credits=UserProfile.credits + award)
        )

    await db.commit()

    updated = (
        await db.execute(
            select(ProductFeedback)
            .where(ProductFeedback.id == feedback_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    submitter_email, submitter_nickname, submitter_credits = await _load_submitter_info(
        db, updated.user_id
    )
    return AdminFeedbackReviewResponse(
        id=updated.id,
        user_id=updated.user_id,
        submitter_email=submitter_email,
        submitter_nickname=submitter_nickname,
        category=updated.category,
        details=updated.details,
        want_email_followup=bool(updated.want_email_followup),
        contact_email=updated.contact_email,
        page_context=updated.page_context,
        status=updated.status,
        admin_reply=updated.admin_note,
        rewarded_credits=int(updated.credits_awarded or 0),
        reviewed_by=updated.reviewed_by,
        reviewed_at=ensure_utc(updated.reviewed_at),
        created_at=ensure_utc(updated.created_at) or updated.created_at,
        submitter_credits=submitter_credits,
    )


@router.get("/interview-submissions", response_model=AdminInterviewListResponse)
async def list_admin_interview_submissions(
    status: AdminStatusFilter = Query(default="pending"),
    _admin: tuple[User, UserProfile] = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
) -> AdminInterviewListResponse:
    pending_count = int(
        (
            await db.execute(
                select(func.count(CompanyInterviewQuestion.id)).where(
                    CompanyInterviewQuestion.status == "pending"
                )
            )
        ).scalar_one()
        or 0
    )

    stmt = (
        select(CompanyInterviewQuestion, UserProfile, User)
        .outerjoin(UserProfile, UserProfile.id == CompanyInterviewQuestion.user_id)
        .outerjoin(User, User.id == UserProfile.user_id)
    )
    if status == "pending":
        stmt = stmt.where(CompanyInterviewQuestion.status == "pending")
    elif status == "approved":
        stmt = stmt.where(
            CompanyInterviewQuestion.status.in_(("published", "approved"))
        )
    elif status == "rejected":
        stmt = stmt.where(CompanyInterviewQuestion.status == "rejected")
    stmt = stmt.order_by(desc(CompanyInterviewQuestion.created_at))

    rows = (await db.execute(stmt)).all()
    items = [
        AdminInterviewItem(
            id=q.id,
            user_id=q.user_id,
            submitter_email=(u.email if u is not None else (p.email if p else None)),
            submitter_nickname=(
                u.nickname if u is not None else (p.username if p else None)
            ),
            company_name=q.company_name,
            job_title=q.job_title,
            interview_round=q.interview_round,
            question_type=q.question_type,
            question_text=q.question_text,
            answer_hint=q.answer_hint,
            status=q.status,
            admin_reply=q.admin_reply,
            rewarded_credits=int(q.credits_awarded or 0),
            reviewed_by=q.reviewed_by,
            reviewed_at=ensure_utc(q.reviewed_at),
            created_at=ensure_utc(q.created_at) or q.created_at,
        )
        for q, p, u in rows
    ]
    return AdminInterviewListResponse(
        total=len(items),
        pending_count=pending_count,
        items=items,
    )


@router.post(
    "/interview-submissions/{submission_id}/review",
    response_model=AdminInterviewReviewResponse,
)
async def review_admin_interview_submission(
    submission_id: uuid.UUID,
    req: AdminReviewDecisionRequest,
    admin_pair: tuple[User, UserProfile] = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
) -> AdminInterviewReviewResponse:
    admin_user, _ = admin_pair
    entry = await db.get(CompanyInterviewQuestion, submission_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="未找到对应的面经分享记录。")

    is_approve = req.decision == "approve"
    new_status = "published" if is_approve else "rejected"
    award = INTERVIEW_APPROVE_CREDITS if is_approve else 0
    cleaned_reply = (
        req.admin_reply.strip()
        if (req.admin_reply and req.admin_reply.strip())
        else None
    )
    now_utc = datetime.now(timezone.utc)

    res = await db.execute(
        update(CompanyInterviewQuestion)
        .where(
            CompanyInterviewQuestion.id == submission_id,
            CompanyInterviewQuestion.status == "pending",
        )
        .values(
            status=new_status,
            credits_awarded=award,
            admin_reply=cleaned_reply,
            reviewed_by=admin_user.id,
            reviewed_at=now_utc,
        )
    )
    if (res.rowcount or 0) == 0:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="该面经分享已完成审核，严禁重复审核或重复发放点数。",
        )

    if award > 0 and entry.user_id is not None:
        await db.execute(
            update(UserProfile)
            .where(UserProfile.id == entry.user_id)
            .values(credits=UserProfile.credits + award)
        )

    await db.commit()

    updated = (
        await db.execute(
            select(CompanyInterviewQuestion)
            .where(CompanyInterviewQuestion.id == submission_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    submitter_email, submitter_nickname, submitter_credits = await _load_submitter_info(
        db, updated.user_id
    )
    return AdminInterviewReviewResponse(
        id=updated.id,
        user_id=updated.user_id,
        submitter_email=submitter_email,
        submitter_nickname=submitter_nickname,
        company_name=updated.company_name,
        job_title=updated.job_title,
        interview_round=updated.interview_round,
        question_type=updated.question_type,
        question_text=updated.question_text,
        answer_hint=updated.answer_hint,
        status=updated.status,
        admin_reply=updated.admin_reply,
        rewarded_credits=int(updated.credits_awarded or 0),
        reviewed_by=updated.reviewed_by,
        reviewed_at=ensure_utc(updated.reviewed_at),
        created_at=ensure_utc(updated.created_at) or updated.created_at,
        submitter_credits=submitter_credits,
    )
