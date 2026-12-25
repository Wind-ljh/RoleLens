"""Offline tests for static model routing, fallback chain, fast-fail, and sanitized logs."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.auth import shanghai_today
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import Job
from backend.app.models.resume import Resume
from backend.app.models.user import UserProfile
from backend.app.services.copilot.llm_provider import (
    CopilotLLMAuthError,
    OpenAICompatibleCopilotLLM,
    get_copilot_llm_provider,
    resolve_model_chain,
)


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "JSON"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT"


class _AsyncSqliteAdapter:
    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    def add(self, instance: object) -> None:
        self._sync.add(instance)

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self._sync.execute(statement, *args, **kwargs)

    async def get(self, entity: Any, ident: Any) -> Any:
        return self._sync.get(entity, ident)

    async def flush(self) -> None:
        self._sync.flush()

    async def commit(self) -> None:
        self._sync.commit()

    async def rollback(self) -> None:
        self._sync.rollback()

    async def refresh(self, instance: object) -> None:
        self._sync.refresh(instance)


def _make_settings(**overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "_env_file": None,
        "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "LLM_API_KEY": "sk-test-secret-do-not-log-1234567890",
        "LLM_MODEL": "qwen3.7-plus",
        "LLM_MODEL_DEFAULT": "qwen3.7-plus",
        "LLM_MODEL_ADVANCED": "qwen4-max",
        "LLM_MODEL_WRITING": "kimi-k3.1-pro",
        "LLM_FALLBACK_MODELS": "qwen3.7-plus,qwen4-max,kimi-k3.1-pro",
    }
    params.update(overrides)
    return Settings(**params)


def _parse_sse(raw_body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_body.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_raw = "{}"
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_raw = line[5:].strip()
        events.append((event_name, json.loads(data_raw)))
    return events


def test_resolve_model_chain_static_routing_matrix() -> None:
    cfg = _make_settings()

    # High-reasoning / paid advanced tier -> qwen4-max first
    assert resolve_model_chain("tailor_resume", cfg) == [
        "qwen4-max",
        "qwen3.7-plus",
        "kimi-k3.1-pro",
    ]
    assert resolve_model_chain("mock_interview", cfg, mock_round=3) == [
        "qwen4-max",
        "qwen3.7-plus",
        "kimi-k3.1-pro",
    ]

    # Fast structured interview sprint -> qwen3.7-plus first, qwen4-max fallback
    assert resolve_model_chain("interview_sprint", cfg) == [
        "qwen3.7-plus",
        "qwen4-max",
        "kimi-k3.1-pro",
    ]

    # Chinese writing tier -> kimi-k3.1-pro first
    assert resolve_model_chain("cover_letter", cfg) == [
        "kimi-k3.1-pro",
        "qwen3.7-plus",
        "qwen4-max",
    ]

    # High-frequency balanced tier -> qwen3.7-plus first
    for act in ("search", "job_diagnose", "skill_gap", "question_star"):
        assert resolve_model_chain(act, cfg) == [
            "qwen3.7-plus",
            "kimi-k3.1-pro",
            "qwen4-max",
        ]
    for rnd in (1, 2):
        assert resolve_model_chain("mock_interview", cfg, mock_round=rnd) == [
            "qwen3.7-plus",
            "kimi-k3.1-pro",
            "qwen4-max",
        ]

    # Backward compatibility: falls back to LLM_MODEL when LLM_MODEL_DEFAULT is empty
    legacy_cfg = _make_settings(LLM_MODEL_DEFAULT="", LLM_MODEL="qwen-plus-legacy")
    assert resolve_model_chain("job_diagnose", legacy_cfg)[0] == "qwen-plus-legacy"


@pytest.mark.asyncio
async def test_shared_client_request_timeouts_and_transport_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeouts = []

    def handle(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        if len(timeouts) == 1:
            return httpx.Response(429)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"},
            text='data: {"choices":[{"delta":{"content":"{}"}}]}\n\ndata: [DONE]\n\n',
        )

    cfg = _make_settings(COPILOT_LLM_TIMEOUT_SECONDS=7, COPILOT_LLM_CONNECT_TIMEOUT_SECONDS=2)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), timeout=99) as shared:
        monkeypatch.setattr("backend.app.services.copilot.llm_provider.get_http_client", lambda: shared)
        provider = OpenAICompatibleCopilotLLM(cfg)
        result = await provider.generate_json(system_prompt="s", user_prompt="u", model_chain=["a", "b"])
        assert result == {}
        stream = provider.stream_text(system_prompt="s", user_prompt="u", timeout_seconds=3)
        assert [part async for part in stream] == ["{}"]
        assert not shared.is_closed and shared.timeout.read == 99
        assert timeouts == [
            {"connect": 2, "read": read, "write": 30, "pool": 10} for read in (7, 7, 3)
        ]

        def isolated(request: httpx.Request) -> httpx.Response:
            assert request.extensions["timeout"]["read"] == 4
            return httpx.Response(200, json={"choices": [{"message": {"content": "{\"ok\":true}"}}]})

        custom = OpenAICompatibleCopilotLLM(
            _make_settings(COPILOT_LLM_READ_TIMEOUT_SECONDS=4), transport=httpx.MockTransport(isolated)
        )
        assert await custom.generate_json(system_prompt="s", user_prompt="u") == {"ok": True}
        assert len(timeouts) == 3


@pytest.mark.asyncio
async def test_stream_pre_first_token_fallback_on_quota_429_and_timeout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="jobpilot.copilot.llm")
    cfg = _make_settings()
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        attempts.append(model)
        if model == "qwen3.7-plus":
            return httpx.Response(
                403,
                json={"error": {"code": "AllocationQuota.FreeTierOnly", "message": "用完即停"}},
            )
        if model == "kimi-k3.1-pro":
            raise httpx.ReadTimeout("simulated timeout")
        sse = (
            'data: {"choices":[{"delta":{"content":"来自兜底模型"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"的流式回复"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse.encode("utf-8"),
        )

    client = OpenAICompatibleCopilotLLM(
        cfg, transport=httpx.MockTransport(handler)
    )
    chunks: list[str] = []
    async for ch in client.stream_text(
        system_prompt="sys",
        user_prompt="user",
        model_chain=resolve_model_chain("job_diagnose", cfg),
        action_type="job_diagnose",
    ):
        chunks.append(ch)

    assert attempts == ["qwen3.7-plus", "kimi-k3.1-pro", "qwen4-max"]
    assert "".join(chunks) == "来自兜底模型的流式回复"
    # Warning logs include action_type & failed model, NEVER the API key
    log_text = caplog.text
    assert "job_diagnose" in log_text
    assert "qwen3.7-plus" in log_text
    assert "kimi-k3.1-pro" in log_text
    assert cfg.llm_api_key not in log_text


@pytest.mark.asyncio
async def test_auth_401_and_non_quota_403_fast_fail_single_attempt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="jobpilot.copilot.llm")
    cfg = _make_settings()

    for status_code, body in (
        (401, {"error": {"message": f"Invalid key {cfg.llm_api_key}"}}),
        (403, {"error": {"message": "AccessDenied: model permission denied"}}),
    ):
        attempts: list[str] = []

        def handler(
            request: httpx.Request,
            _sc: int = status_code,
            _b: dict[str, Any] = body,
        ) -> httpx.Response:
            attempts.append(json.loads(request.content.decode("utf-8"))["model"])
            return httpx.Response(_sc, json=_b)

        client = OpenAICompatibleCopilotLLM(
            cfg, transport=httpx.MockTransport(handler)
        )
        with pytest.raises(CopilotLLMAuthError):
            await client.generate_json(
                system_prompt="sys",
                user_prompt="user",
                model_chain=resolve_model_chain("tailor_resume", cfg),
                action_type="tailor_resume",
            )
        # MUST stop after exactly 1 attempt (no pointless fallback polling)
        assert attempts == ["qwen4-max"]

    # Ensure API key NEVER leaks into logs
    assert cfg.llm_api_key not in caplog.text


def test_full_chain_failure_emits_error_and_charges_zero_quota() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    cfg = _make_settings()
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(json.loads(request.content.decode("utf-8"))["model"])
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    def _override_db() -> Generator[_AsyncSqliteAdapter, None, None]:
        db = SessionLocal()
        try:
            yield _AsyncSqliteAdapter(db)
        finally:
            db.close()

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_copilot_llm_provider] = (
        lambda: OpenAICompatibleCopilotLLM(
            cfg, transport=httpx.MockTransport(handler)
        )
    )

    with SessionLocal() as s:
        user = UserProfile(
            id=uuid.uuid4(),
            username="fallback_user",
            email="fb@jobpilot.local",
            education_level="本科",
            graduation_cohort="2027",
            plan_tier="free",
            credits=6,
            daily_llm_calls=0,
            free_daily_advanced_used=0,
            daily_quota_reset_date=shanghai_today(),
        )
        s.add(user)
        s.flush()
        resume = Resume(
            id=uuid.uuid4(),
            user_id=user.id,
            file_name="cv.pdf",
            file_type="pdf",
            file_hash="h" * 64,
            version_label="默认版",
            is_active=True,
            resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python FastAPI"}],
            parsed_profile={"extracted_skills": ["Python", "FastAPI"]},
        )
        job = Job(
            id=uuid.uuid4(),
            title="AI 工程实习生",
            company_name="星辰智能",
            city="重庆",
            category="AI",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="熟悉 Python 与 FastAPI。",
            description_chunks=[{"chunk_id": "c1", "text": "熟悉 Python 与 FastAPI。"}],
            is_active=True,
            published_at=datetime.now(timezone.utc),
        )
        s.add_all([resume, job])
        s.commit()
        uid, rid, jid = str(user.id), str(resume.id), str(job.id)

    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/copilot/chat/stream",
                headers={"X-User-Id": uid},
                json={
                    "action_type": "tailor_resume",
                    "job_id": jid,
                    "resume_id": rid,
                    "message": "帮我优化简历",
                },
            )
            assert resp.status_code == 200
            events = _parse_sse(resp.text)
            assert any(name == "error" for name, _ in events)
            assert not any(name == "quota" for name, _ in events)
            assert len(attempts) == 3

            prof = client.get("/api/profile", headers={"X-User-Id": uid}).json()
            assert prof["credits"] == 6
            assert prof["free_daily_advanced_remaining"] == 1
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


@pytest.mark.asyncio
async def test_copilot_stream_sends_include_usage_and_logs_cached_tokens(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen_payloads: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        sse_body = (
            'data: {"choices":[{"delta":{"content":"你好，"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"匹配度较高"}}]}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":1200,"completion_tokens":80,"prompt_tokens_details":{"cached_tokens":1024}}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_body.encode("utf-8"),
        )

    llm = OpenAICompatibleCopilotLLM(
        _make_settings(),
        transport=httpx.MockTransport(handle),
    )
    caplog.set_level(logging.INFO, logger="jobpilot.copilot.llm")

    chunks = [
        delta
        async for delta in llm.stream_text(
            system_prompt="sys",
            user_prompt="user",
            model_chain=["qwen3.7-plus"],
            action_type="general_qa",
        )
    ]

    assert "".join(chunks) == "你好，匹配度较高"
    assert seen_payloads[0]["stream_options"] == {"include_usage": True}
    assert (
        "prompt_tokens=1200 completion_tokens=80 cached_tokens=1024" in caplog.text
    )


@pytest.mark.asyncio
async def test_copilot_stream_tolerates_missing_usage_chunk(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        del request
        sse_body = (
            'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse_body.encode("utf-8"),
        )

    llm = OpenAICompatibleCopilotLLM(
        _make_settings(),
        transport=httpx.MockTransport(handle),
    )
    caplog.set_level(logging.INFO, logger="jobpilot.copilot.llm")

    chunks = [
        delta
        async for delta in llm.stream_text(
            system_prompt="sys",
            user_prompt="user",
            model_chain=["qwen3.7-plus"],
            action_type="general_qa",
        )
    ]

    assert "".join(chunks) == "ok"
    assert (
        "prompt_tokens=None completion_tokens=None cached_tokens=None" in caplog.text
    )
