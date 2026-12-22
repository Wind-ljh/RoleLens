"""Product support feedback routes and internal admin adoption review endpoint."""

from __future__ import annotations

import hmac
import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import get_current_user
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.community import ProductFeedback
from backend.app.models.user import UserProfile
from backend.app.schemas.support_feedback import (
    ProductFeedbackCreateRequest,
    ProductFeedbackItem,
    ProductFeedbackListResponse,
    ProductFeedbackReviewRequest,
    ProductFeedbackReviewResponse,
)
from backend.app.services.freshness import ensure_utc, shanghai_day_utc_bounds

router = APIRouter(tags=["support-feedback"])

_EMAIL_FORMAT_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DAILY_FEEDBACK_LIMIT = 5


def _to_feedback_item(fb: ProductFeedback) -> ProductFeedbackItem:
    return ProductFeedbackItem(
        id=fb.id,
        user_id=fb.user_id,
        category=fb.category,  # type: ignore[arg-type]
        details=fb.details,
        want_email_followup=bool(fb.want_email_followup),
        contact_email=fb.contact_email,
        page_context=fb.page_context,
        status=fb.status,  # type: ignore[arg-type]
        credits_awarded=fb.credits_awarded,
        admin_note=fb.admin_note,
        admin_reply=fb.admin_note,
        reviewed_by=fb.reviewed_by,
        reviewed_at=ensure_utc(fb.reviewed_at),
        created_at=ensure_utc(fb.created_at) or fb.created_at,
    )


@router.post("/api/support-feedback", response_model=ProductFeedbackItem)
async def submit_product_feedback(
    req: ProductFeedbackCreateRequest,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ProductFeedbackItem:
    cleaned_details = req.details.strip()
    if len(cleaned_details) < 10 or len(cleaned_details) > 2000:
        raise HTTPException(
            status_code=422,
            detail="反馈内容去空白后长度需在 10 至 2000 字之间。",
        )

    cleaned_email = (
        req.contact_email.strip()
        if (req.contact_email and req.contact_email.strip())
        else None
    )
    if req.want_email_followup and cleaned_email is not None:
        if not _EMAIL_FORMAT_RE.match(cleaned_email):
            raise HTTPException(
                status_code=422,
                detail="联系邮箱格式不正确。",
            )

    cleaned_context = (
        req.page_context.strip()[:255]
        if (req.page_context and req.page_context.strip())
        else None
    )

    now_utc = datetime.now(timezone.utc)
    day_start_utc, day_end_utc = shanghai_day_utc_bounds(now_utc)
    today_count = int(
        (
            await db.execute(
                select(func.count(ProductFeedback.id)).where(
                    ProductFeedback.user_id == user.id,
                    ProductFeedback.created_at >= day_start_utc,
                    ProductFeedback.created_at < day_end_utc,
                )
            )
        ).scalar_one()
        or 0
    )
    if today_count >= DAILY_FEEDBACK_LIMIT:
        raise HTTPException(
            status_code=429,
            detail=f"今日反馈提交已达上限（每日最多 {DAILY_FEEDBACK_LIMIT} 条），请明日再试。",
        )

    fb = ProductFeedback(
        user_id=user.id,
        category=req.category,
        details=cleaned_details,
        want_email_followup=bool(req.want_email_followup),
        contact_email=cleaned_email,
        page_context=cleaned_context,
        status="pending",
        credits_awarded=0,
        created_at=now_utc,
    )
    db.add(fb)
    await db.commit()
    return _to_feedback_item(fb)


@router.get("/api/support-feedback/mine", response_model=ProductFeedbackListResponse)
async def list_my_product_feedback(
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ProductFeedbackListResponse:
    rows = (
        await db.execute(
            select(ProductFeedback)
            .where(ProductFeedback.user_id == user.id)
            .order_by(desc(ProductFeedback.created_at))
        )
    ).scalars().all()
    items = [_to_feedback_item(r) for r in rows]
    return ProductFeedbackListResponse(total=len(items), items=items)


@router.post(
    "/internal/support-feedback/{feedback_id}/review",
    response_model=ProductFeedbackReviewResponse,
)
async def review_product_feedback(
    feedback_id: uuid.UUID,
    req: ProductFeedbackReviewRequest,
    x_admin_secret: str | None = Header(default=None, alias="X-Admin-Secret"),
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> ProductFeedbackReviewResponse:
    expected_secret = settings.admin_api_secret or settings.ingest_hmac_secret
    if (
        not expected_secret
        or not x_admin_secret
        or not hmac.compare_digest(x_admin_secret, expected_secret)
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing X-Admin-Secret header.",
        )

    fb = await db.get(ProductFeedback, feedback_id)
    if fb is None:
        raise HTTPException(
            status_code=404,
            detail=f"ProductFeedback {feedback_id} not found.",
        )

    award = (
        (5 if req.credits_to_award is None else int(req.credits_to_award))
        if req.decision == "adopted"
        else 0
    )
    cleaned_note = (
        req.admin_note.strip()
        if (req.admin_note and req.admin_note.strip())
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
            status=req.decision,
            credits_awarded=award,
            admin_note=cleaned_note,
            reviewed_at=now_utc,
        )
    )
    if (res.rowcount or 0) == 0:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="该反馈已完成审核，严禁重复操作或重复发放点数。",
        )

    if award > 0:
        await db.execute(
            update(UserProfile)
            .where(UserProfile.id == fb.user_id)
            .values(credits=UserProfile.credits + award)
        )

    await db.commit()

    updated_fb = (
        await db.execute(
            select(ProductFeedback)
            .where(ProductFeedback.id == feedback_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    current_credits = int(
        (
            await db.execute(
                select(UserProfile.credits).where(UserProfile.id == updated_fb.user_id)
            )
        ).scalar_one()
    )
    item = _to_feedback_item(updated_fb)
    return ProductFeedbackReviewResponse(
        **item.model_dump(),
        current_credits=current_credits,
    )
