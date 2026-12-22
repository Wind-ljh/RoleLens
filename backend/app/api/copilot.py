"""FastAPI routes for Phase 5A AI Copilot SSE streaming, Silence Gate, and sessions."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import get_current_user
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.session import SearchSession
from backend.app.models.user import UserProfile
from backend.app.schemas.copilot import (
    CopilotChatRequest,
    SessionStateResponse,
    SkillGapResponse,
)
from backend.app.services.copilot.llm_provider import (
    CopilotLLMProvider,
    get_copilot_llm_provider,
)
from backend.app.services.copilot.orchestrator import (
    preflight_action_quota,
    stream_copilot_events,
)
from backend.app.services.copilot.tools import (
    evaluate_silence_gate,
    resolve_effective_action_type,
)

router = APIRouter(prefix="/api/copilot", tags=["copilot"])


@router.post("/chat/stream")
async def copilot_chat_stream(
    req: CopilotChatRequest,
    user: UserProfile = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
    llm: CopilotLLMProvider = Depends(get_copilot_llm_provider),
) -> StreamingResponse:
    """Stream Copilot status, text deltas, structured cards, and atomic quota snapshots via SSE."""
    existing_session: SearchSession | None = None
    if req.session_id is not None:
        candidate = await db.get(SearchSession, req.session_id)
        if candidate is not None and candidate.user_id == user.id:
            existing_session = candidate
    effective_action = resolve_effective_action_type(req, existing_session)
    effective_req = req.model_copy(update={"action_type": effective_action})

    cost_credits, is_advanced, count_daily_llm = await preflight_action_quota(
        db, user, settings, effective_req, existing_session=existing_session
    )
    generator = stream_copilot_events(
        db=db,
        user=user,
        settings=settings,
        req=effective_req,
        llm=llm,
        cost_credits=cost_credits,
        is_advanced=is_advanced,
        count_daily_llm=count_daily_llm,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/skill-gap", response_model=SkillGapResponse)
async def copilot_skill_gap(
    resume_id: uuid.UUID | None = Query(default=None),
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> SkillGapResponse:
    """Free deterministic cross-job common skill gap check (silent unless thresholds are met)."""
    return await evaluate_silence_gate(db, user, resume_id)


@router.get("/sessions/{session_id}", response_model=SessionStateResponse)
async def copilot_get_session(
    session_id: uuid.UUID,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> SessionStateResponse:
    """Inspect persisted SearchContext and mock interview progress for a session."""
    session = await db.get(SearchSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="未找到对应会话。")
    return SessionStateResponse(
        session_id=session.id,
        version=int(session.version or 1),
        search_context=dict(session.search_context or {}),
        mock_interview_state=session.mock_interview_state,
    )
