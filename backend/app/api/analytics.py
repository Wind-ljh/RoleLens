"""Public lightweight pageview collector & admin-only operational analytics routes."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import (
    _extract_bearer_token,
    decode_access_token,
    require_admin,
    shanghai_today,
)
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.analytics import PageViewEvent
from backend.app.models.user import User, UserProfile
from backend.app.schemas.analytics import (
    AdminAnalyticsOverviewResponse,
    PageViewTrackRequest,
    PageViewTrackResponse,
)
from backend.app.services.analytics_service import (
    build_admin_analytics_overview,
    get_pageview_deduplicator,
    is_bot_user_agent,
    is_ignored_path,
    normalize_track_path,
)

logger = logging.getLogger("jobpilot.analytics.api")

router = APIRouter(tags=["analytics"])


def _try_extract_user_id(request: Request, settings: Settings) -> uuid.UUID | None:
    """Best-effort decode of Bearer JWT; never fails or raises 401."""
    token = _extract_bearer_token(request)
    if not token:
        return None
    try:
        payload = decode_access_token(token, settings)
        sub = payload.get("sub")
        return uuid.UUID(str(sub)) if sub else None
    except Exception:  # noqa: BLE001
        return None


@router.post("/api/analytics/pageview", response_model=PageViewTrackResponse)
async def track_pageview(
    req: PageViewTrackRequest,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> PageViewTrackResponse:
    """Lightweight anonymous page view beacon (bot/admin filtered + 5s debounce)."""
    ua = request.headers.get("user-agent")
    if is_bot_user_agent(ua):
        return PageViewTrackResponse(accepted=False, reason="bot_filtered")

    clean_path = normalize_track_path(req.path)
    if is_ignored_path(clean_path):
        return PageViewTrackResponse(accepted=False, reason="path_ignored")

    visitor_id = req.visitor_id.strip()[:64]
    if len(visitor_id) < 4:
        return PageViewTrackResponse(accepted=False, reason="invalid_visitor")

    if not get_pageview_deduplicator().allow(visitor_id, clean_path):
        return PageViewTrackResponse(accepted=False, reason="debounced")

    user_id = _try_extract_user_id(request, settings)
    try:
        db.add(
            PageViewEvent(
                event_date=shanghai_today(),
                visitor_id=visitor_id,
                user_id=user_id,
                path=clean_path,
            )
        )
        await db.commit()
        return PageViewTrackResponse(accepted=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to record pageview event: %s", type(exc).__name__)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return PageViewTrackResponse(accepted=False, reason="storage_error")


@router.get(
    "/api/admin/analytics/overview",
    response_model=AdminAnalyticsOverviewResponse,
)
async def get_admin_analytics_overview(
    days: int = Query(default=14, description="统计天数，仅支持 7 / 14 / 30"),
    _admin: tuple[User, UserProfile] = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
) -> AdminAnalyticsOverviewResponse:
    """Return zero-filled UTC+8 operational analytics strictly for admin accounts."""
    if days not in (7, 14, 30):
        raise HTTPException(status_code=422, detail="days 参数仅支持 7、14 或 30。")
    return await build_admin_analytics_overview(db, days=days)
