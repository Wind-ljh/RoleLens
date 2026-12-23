"""SSE streaming orchestrator coordinating preflight quota checks, tools, and atomic charging."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import consume_copilot_quota_atomic, preflight_copilot_quota
from backend.app.core.config import Settings
from backend.app.models.session import SearchSession
from backend.app.models.user import UserProfile
from backend.app.schemas.copilot import CopilotChatRequest, QuotaEventPayload
from backend.app.services.analytics_service import record_ai_usage_safe
from backend.app.services.copilot.llm_provider import (
    CopilotLLMAuthError,
    CopilotLLMError,
    CopilotLLMProvider,
    CopilotLLMTimeoutError,
    action_timeout_seconds,
)
from backend.app.services.copilot.tools import (
    ToolOutcome,
    load_or_create_session,
    run_cover_letter_tool,
    run_general_qa_tool,
    run_interview_sprint_tool,
    run_job_diagnose_tool,
    run_mock_interview_tool,
    run_question_star_tool,
    run_search_tool,
    run_skill_gap_tool,
    run_tailor_resume_tool,
)

logger = logging.getLogger("jobpilot.copilot.orchestrator")

_STAGE_LABELS: dict[str, str] = {
    "search": "正在按你的筛选条件检索最新岗位...",
    "job_diagnose": "正在核对岗位原文与你的脱敏简历...",
    "tailor_resume": "正在对齐岗位核心要求并校验防编造边界...",
    "skill_gap": "正在统计近期可核验岗位的共性技能要求...",
    "interview_sprint": "正在结合站内真实面经整理 Top 5 必考突击清单...",
    "question_star": "正在结合你的真实项目经历构建 STAR 答题框架...",
    "mock_interview": "面试官正在审阅你的回答并准备追问...",
    "cover_letter": "正在基于脱敏简历起草并保护你的联系方式...",
    "general_qa": "正在结合你的脱敏简历与求职画像思考回复...",
}

_KEEPALIVE_INTERVAL_SECONDS = 4.0


def resolve_action_pricing(
    req: CopilotChatRequest,
    existing_session: SearchSession | None = None,
) -> tuple[int, bool, bool]:
    """Return `(cost_credits, is_advanced, count_daily_llm)` for an action.

    Unified credit rules (free browse/recommend/evidence endpoints NEVER pass here):
    - general_qa / search / job_diagnose / skill_gap / question_star: 1 credit/call
    - mock_interview: 1 credit per 3-round session (round 1 only; rounds 2 & 3 = 0)
    - cover_letter: 1 credit/call (eligible for daily free advanced trial)
    - tailor_resume / interview_sprint: 2 credits/call (eligible for daily free advanced trial)
    """
    if req.action_type == "search":
        return (1, False, True)
    if req.action_type == "job_diagnose":
        return (1, False, True)
    if req.action_type == "tailor_resume":
        return (2, True, True)
    if req.action_type == "skill_gap":
        return (1, False, True)
    if req.action_type == "interview_sprint":
        return (2, True, True)
    if req.action_type == "question_star":
        return (1, False, True)
    if req.action_type == "mock_interview":
        state = (
            existing_session.mock_interview_state
            if existing_session is not None
            and isinstance(existing_session.mock_interview_state, dict)
            else None
        )
        is_round_1 = (
            bool(req.reset_mock)
            or not state
            or bool(state.get("completed"))
            or int(state.get("current_round") or 0) == 0
        )
        # Charge strictly 1 credit on round 1 only; rounds 2 & 3 in the same mock session are free.
        return (1, False, False) if is_round_1 else (0, False, False)
    if req.action_type == "cover_letter":
        return (1, True, True)
    if req.action_type == "general_qa":
        return (1, False, True)
    return (1, False, True)


def format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


async def preflight_action_quota(
    db: AsyncSession,
    user: UserProfile,
    settings: Settings,
    req: CopilotChatRequest,
    existing_session: SearchSession | None = None,
) -> tuple[int, bool, bool]:
    """Validate quota BEFORE opening SSE stream so insufficient quota returns clean HTTP 429."""
    cost_credits, is_advanced, count_daily_llm = resolve_action_pricing(
        req, existing_session=existing_session
    )
    await preflight_copilot_quota(
        db,
        user,
        settings,
        cost_credits=cost_credits,
        is_advanced=is_advanced,
        count_daily_llm=count_daily_llm,
        allow_credit_rollover=True,
    )
    return cost_credits, is_advanced, count_daily_llm


async def stream_copilot_events(
    *,
    db: AsyncSession,
    user: UserProfile,
    settings: Settings,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    cost_credits: int,
    is_advanced: bool,
    count_daily_llm: bool,
) -> AsyncIterator[str]:
    """Yield standardized SSE frames; guarantee ZERO charge on upstream failure/timeout."""
    t0 = time.perf_counter()
    usage_feature = (
        "mock_interview"
        if req.action_type == "mock_interview"
        else ("job_match" if req.action_type == "job_diagnose" else "copilot_chat")
    )
    profile_id = user.id
    usage_user_id = user.user_id or profile_id
    try:
        session = await load_or_create_session(db, user, req.session_id)
        session_id = str(session.id)
        stage_msg = _STAGE_LABELS.get(req.action_type, "正在处理你的请求...")
        yield format_sse(
            "status",
            {
                "stage": req.action_type,
                "message": stage_msg,
                "session_id": session_id,
            },
        )

        event_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        emitted_delta = False

        async def _emit_delta(text: str) -> None:
            await event_queue.put(("delta", {"text": text}))

        async def _run_tool() -> ToolOutcome:
            if req.action_type == "search":
                return await run_search_tool(db, user, session, req)
            if req.action_type == "job_diagnose":
                return await run_job_diagnose_tool(
                    db, user, session, req, llm, settings=settings, on_delta=_emit_delta
                )
            if req.action_type == "tailor_resume":
                return await run_tailor_resume_tool(
                    db, user, session, req, llm, settings=settings
                )
            if req.action_type == "skill_gap":
                return await run_skill_gap_tool(
                    db, user, session, req, llm, settings=settings, on_delta=_emit_delta
                )
            if req.action_type == "general_qa":
                return await run_general_qa_tool(
                    db, user, session, req, llm, settings=settings, on_delta=_emit_delta
                )
            if req.action_type == "interview_sprint":
                return await run_interview_sprint_tool(
                    db, user, session, req, llm, settings=settings
                )
            if req.action_type == "question_star":
                return await run_question_star_tool(
                    db, user, session, req, llm, settings=settings
                )
            if req.action_type == "mock_interview":
                return await run_mock_interview_tool(
                    db, user, session, req, llm, settings=settings
                )
            if req.action_type == "cover_letter":
                return await run_cover_letter_tool(
                    db, user, session, req, llm, settings=settings
                )
            raise HTTPException(status_code=422, detail="暂不支持的操作类型。")

        async def _runner() -> None:
            # Bound the producer, not the SSE generator: keepalives and deltas
            # never reset the budget, and the timer cannot interrupt charging.
            try:
                if req.action_type == "search":
                    result = await _run_tool()
                else:
                    async with asyncio.timeout(action_timeout_seconds(settings)) as timer:
                        result = await _run_tool()
                    if timer.expired():  # A provider may have suppressed cancellation.
                        raise TimeoutError
                event_queue.put_nowait(("done_tool", result))
            except BaseException as exc:  # noqa: BLE001
                if isinstance(exc, TimeoutError) and req.action_type != "search":
                    exc = CopilotLLMTimeoutError("AI 服务响应超时，本次未扣除点数。")
                event_queue.put_nowait(("error_tool", exc))

        task = asyncio.create_task(_runner())
        outcome: ToolOutcome | None = None
        try:
            while True:
                try:
                    kind, payload = await asyncio.wait_for(
                        event_queue.get(), timeout=_KEEPALIVE_INTERVAL_SECONDS
                    )
                except asyncio.TimeoutError:
                    elapsed = int(time.perf_counter() - t0)
                    yield format_sse(
                        "status",
                        {
                            "stage": req.action_type,
                            "message": f"{stage_msg}（已用时约 {elapsed} 秒）",
                            "session_id": session_id,
                        },
                    )
                    continue
                if kind == "delta":
                    emitted_delta = True
                    yield format_sse("delta", payload)
                elif kind == "done_tool":
                    outcome = payload
                    break
                elif kind == "error_tool":
                    raise payload
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        assert outcome is not None
        if not emitted_delta:
            if outcome.streamed_chunks:
                for chunk in outcome.streamed_chunks:
                    if chunk:
                        yield format_sse("delta", {"text": chunk})
            elif outcome.narrative:
                yield format_sse("delta", {"text": outcome.narrative})

        if outcome.card is not None:
            yield format_sse("card", outcome.card)

        if outcome.should_charge and (cost_credits > 0 or is_advanced or count_daily_llm):
            charge = await consume_copilot_quota_atomic(
                db,
                profile_id,
                settings,
                cost_credits=cost_credits,
                is_advanced=is_advanced,
                count_daily_llm=count_daily_llm,
                allow_credit_rollover=True,
            )
            quota_payload = QuotaEventPayload(
                credits=charge.credits,
                free_daily_advanced_remaining=charge.free_daily_advanced_remaining,
                used_free_daily_quota=charge.used_free_daily_quota,
                daily_llm_calls=charge.daily_llm_calls,
                daily_quota_limit=charge.daily_quota_limit,
                free_daily_basic_remaining=charge.free_daily_basic_remaining,
                free_daily_basic_limit=charge.free_daily_basic_limit,
                used_credit_rollover=charge.used_credit_rollover,
                is_unlimited=charge.is_unlimited,
                notice=charge.notice,
            )
            yield format_sse("quota", quota_payload.model_dump())

        await record_ai_usage_safe(
            db,
            user_id=usage_user_id,
            feature=usage_feature,
            status="success",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            action_detail=req.action_type,
        )
        yield format_sse(
            "done",
            {
                "session_id": str(outcome.session_id),
                "action_type": req.action_type,
            },
        )
    except CopilotLLMAuthError as exc:
        logger.error(
            "Copilot auth/config failure: action_type=%s model=%s status=%s reason=%s",
            req.action_type,
            exc.model,
            exc.status_code,
            exc,
        )
        await record_ai_usage_safe(
            db,
            user_id=usage_user_id,
            feature=usage_feature,
            status="error",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            action_detail=req.action_type,
        )
        yield format_sse(
            "error",
            {
                "code": "upstream_auth_error",
                "status": exc.status_code or 401,
                "message": "AI 服务配置鉴权失败，本次未扣除任何免费次数或点数，请联系管理员检查模型配置。",
            },
        )
    except CopilotLLMTimeoutError as exc:
        logger.warning(
            "Copilot upstream timeout: action_type=%s model=%s status=%s",
            req.action_type,
            exc.model,
            exc.status_code,
        )
        await record_ai_usage_safe(
            db,
            user_id=usage_user_id,
            feature=usage_feature,
            status="error",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            action_detail=req.action_type,
        )
        yield format_sse(
            "error",
            {
                "code": "upstream_timeout",
                "status": 504,
                "message": str(exc) or "AI 服务响应超时，本次未扣除点数。",
            },
        )
    except CopilotLLMError as exc:
        logger.warning(
            "Copilot upstream error: action_type=%s model=%s status=%s error_type=%s reason=%s",
            req.action_type,
            exc.model,
            exc.status_code,
            type(exc).__name__,
            exc,
        )
        await record_ai_usage_safe(
            db,
            user_id=usage_user_id,
            feature=usage_feature,
            status="error",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            action_detail=req.action_type,
        )
        yield format_sse(
            "error",
            {
                "code": "upstream_unavailable",
                "status": exc.status_code or 502,
                "message": str(exc) or "AI 服务暂时不可用，本次未扣除点数。",
            },
        )
    except HTTPException as exc:
        logger.info(
            "Copilot request rejected: action_type=%s status=%s",
            req.action_type,
            exc.status_code,
        )
        detail = exc.detail
        if isinstance(detail, dict):
            payload = {"status": exc.status_code, **detail}
        else:
            payload = {
                "code": "quota_exceeded" if exc.status_code == 429 else "request_error",
                "status": exc.status_code,
                "message": str(detail),
            }
        yield format_sse("error", payload)
    except Exception:
        logger.exception("Copilot unexpected error: action_type=%s", req.action_type)
        await record_ai_usage_safe(
            db,
            user_id=usage_user_id,
            feature=usage_feature,
            status="error",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            action_detail=req.action_type,
        )
        yield format_sse(
            "error",
            {
                "code": "internal_error",
                "status": 500,
                "message": "处理过程中出现异常，本次未扣除点数，请稍后重试。",
            },
        )
