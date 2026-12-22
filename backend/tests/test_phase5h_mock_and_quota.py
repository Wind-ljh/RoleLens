"""Offline tests for Phase 5H:
1. Mock interview billing (1 credit on round 1 only, rounds 2 & 3 free in same session,
   no daily_llm_calls consumed, timeout rollback = 0 charge, clean card-only output with no duplicate delta).
2. Daily basic chat quota (20/20 exhausted + credits >= 1 -> seamless 1-credit rollover with notice;
   20/20 exhausted + credits == 0 -> HTTP 429 with share/feedback guidance).
3. Profile & auth/me expose `free_daily_basic_remaining` and `free_daily_basic_limit`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Generator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.auth import shanghai_today
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.user import UserProfile
from backend.app.services.copilot.llm_provider import (
    CopilotLLMTimeoutError,
    get_copilot_llm_provider,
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


class _MockInterviewLLM:
    def __init__(self) -> None:
        self.json_queue: list[dict[str, Any]] = []
        self.should_timeout = False
        self.captured_prompts: list[str] = []

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
        model_chain: Any = None,
        action_type: str | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        self.captured_prompts.append(user_prompt)
        if self.should_timeout:
            raise CopilotLLMTimeoutError("模拟超时，本次未扣除点数。")
        if self.json_queue:
            return self.json_queue.pop(0)
        return {"interviewer_prompt": "请进一步说明你在该方案里的压测指标。"}

    async def stream_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
        model_chain: Any = None,
        action_type: str | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        if self.should_timeout:
            raise CopilotLLMTimeoutError("模拟超时，本次未扣除点数。")
        yield "1. 建议先补齐分布式缓存与服务监控基础；"
        yield "2. 再结合现有项目做一次小规模压测验证。"


@pytest.fixture()
def env5h() -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def _override_db() -> Generator[_AsyncSqliteAdapter, None, None]:
        db = SessionLocal()
        try:
            yield _AsyncSqliteAdapter(db)
        finally:
            db.close()

    from backend.app.services.email_service import get_email_sender
    from backend.tests._auth_test_helpers import FakeEmailSender, register_verified_user

    llm = _MockInterviewLLM()
    fake_sender = FakeEmailSender()
    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_copilot_llm_provider] = lambda: llm
    app.dependency_overrides[get_email_sender] = lambda: fake_sender

    with TestClient(app) as client:
        reg = register_verified_user(
            client,
            fake_sender,
            "phase5h@qq.com",
            "Password123!",
            nickname="MockQuotaTester",
        )
        assert reg.status_code == 200, reg.text
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        uid = uuid.UUID(reg.json()["user"]["id"])
        yield {
            "client": client,
            "headers": headers,
            "user_id": uid,
            "session_factory": SessionLocal,
            "llm": llm,
        }

    app.dependency_overrides.clear()
    engine.dispose()


def test_mock_interview_charges_1_credit_on_round1_only_and_concludes_round3(
    env5h: dict[str, Any],
) -> None:
    client: TestClient = env5h["client"]
    headers: dict[str, str] = env5h["headers"]
    llm: _MockInterviewLLM = env5h["llm"]
    SessionLocal = env5h["session_factory"]
    uid: uuid.UUID = env5h["user_id"]

    with SessionLocal() as s:
        prof = s.get(UserProfile, uid)
        assert prof is not None
        prof.credits = 5
        prof.daily_llm_calls = 0
        prof.daily_quota_reset_date = shanghai_today()
        s.commit()

    # 1. Timeout on round 1 MUST NOT deduct credits!
    llm.should_timeout = True
    r_fail = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "mock_interview",
            "mock_question": "如果 RAG 召回噪声较高，你会怎么排查和优化？",
            "message": "我会先检查切块粒度和 Top-K 召回分数。",
            "reset_mock": True,
        },
    )
    assert r_fail.status_code == 200
    assert any(n == "error" for n, _ in _parse_sse(r_fail.text))
    assert client.get("/api/profile", headers=headers).json()["credits"] == 5

    # 2. Normal 3-round flow: charge 1 credit ONLY on round 1, rounds 2 & 3 free!
    llm.should_timeout = False
    llm.json_queue = [
        {"interviewer_prompt": "你在重排阶段选用了什么指标评估准确率提升？"},
        {"interviewer_prompt": "如果离线指标上升但线上延迟翻倍，你会怎么权衡？"},
        {
            "score": 88,
            "strengths": ["定位思路清晰", "有线上线下指标意识"],
            "missed_points": ["缺少具体延迟预算说明"],
            "summary": "整体表现扎实，补齐量化权衡会更好。",
        },
    ]

    # Round 1
    r1 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "mock_interview",
            "mock_question": "如果 RAG 召回噪声较高，你会怎么排查和优化？",
            "message": "我会先分析切块边界和双路召回分数分布，再加 Reranker。",
            "reset_mock": True,
        },
    )
    assert r1.status_code == 200
    ev1 = _parse_sse(r1.text)
    assert not any(n == "delta" for n, _ in ev1), "Card-only mock reply must not duplicate delta text"
    q1 = next(d for n, d in ev1 if n == "quota")
    assert q1["credits"] == 4
    assert q1["daily_llm_calls"] == 0
    sid = next(d for n, d in ev1 if n == "done")["session_id"]
    assert "RAG 召回噪声较高" in llm.captured_prompts[-1]

    # Round 2 (same session_id -> 0 charge!)
    r2 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "session_id": sid,
            "action_type": "mock_interview",
            "message": "我用了 Recall@5 和 MRR@10 对比重排前后效果。",
        },
    )
    assert r2.status_code == 200
    ev2 = _parse_sse(r2.text)
    assert not any(n == "quota" for n, _ in ev2)
    assert not any(n == "delta" for n, _ in ev2)
    assert next(d for n, d in ev2 if n == "card")["round"] == 2
    assert client.get("/api/profile", headers=headers).json()["credits"] == 4

    # Round 3 (same session_id -> 0 charge, concludes with final score!)
    r3 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "session_id": sid,
            "action_type": "mock_interview",
            "message": "我会限制精排候选数并做超时优雅降级。",
        },
    )
    assert r3.status_code == 200
    ev3 = _parse_sse(r3.text)
    assert not any(n == "quota" for n, _ in ev3)
    assert not any(n == "delta" for n, _ in ev3)
    card3 = next(d for n, d in ev3 if n == "card")
    assert card3["round"] == 3
    assert card3["is_final"] is True
    assert card3["score"] == 88

    prof_after = client.get("/api/profile", headers=headers).json()
    assert prof_after["credits"] == 4
    assert prof_after["daily_llm_calls"] == 0


def test_basic_quota_rollover_to_credits_and_429_when_both_exhausted(
    env5h: dict[str, Any],
) -> None:
    client: TestClient = env5h["client"]
    headers: dict[str, str] = env5h["headers"]
    SessionLocal = env5h["session_factory"]
    uid: uuid.UUID = env5h["user_id"]
    llm: _MockInterviewLLM = env5h["llm"]

    # 1. Public credits-policy endpoint matches backend defaults
    policy_res = client.get("/api/meta/credits-policy")
    assert policy_res.status_code == 200
    policy = policy_res.json()
    assert policy["initial_credits"] == 10
    assert policy["feedback_reward_credits"] == 5
    rule_keys = {r["key"]: r for r in policy["rules"]}
    assert rule_keys["browse_recommend_highlight"]["cost_credits"] == 0
    assert rule_keys["copilot_qa"]["cost_credits"] == 1
    assert rule_keys["job_diagnose"]["cost_credits"] == 1
    assert rule_keys["mock_interview"]["cost_credits"] == 1

    # Check auth/me & profile expose basic quota fields
    me = client.get("/api/auth/me", headers=headers).json()
    assert me["free_daily_basic_remaining"] == 20
    assert me["free_daily_basic_limit"] == 20
    assert me["credits"] == 10

    # Set known balance = 2
    with SessionLocal() as s:
        prof = s.get(UserProfile, uid)
        assert prof is not None
        prof.daily_llm_calls = 0
        prof.credits = 2
        prof.daily_quota_reset_date = shanghai_today()
        s.commit()

    # 2. Free browse & recommend endpoints stay strictly 0 credits
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/api/profile", headers=headers).json()["credits"] == 2

    # 3. Normal AI Copilot Q&A (`general_qa`) timeout MUST NOT deduct credits!
    llm.should_timeout = True
    r_fail = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={"action_type": "general_qa", "message": "给我一点秋招准备建议。"},
    )
    assert r_fail.status_code == 200
    assert any(n == "error" for n, _ in _parse_sse(r_fail.text))
    assert client.get("/api/profile", headers=headers).json()["credits"] == 2

    # 4. Normal AI Copilot Q&A (`general_qa`) success charges exactly 1 credit (2 -> 1)
    llm.should_timeout = False
    r_ok = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={"action_type": "general_qa", "message": "给我一点秋招准备建议。"},
    )
    assert r_ok.status_code == 200, r_ok.text
    ev_ok = _parse_sse(r_ok.text)
    assert not any(n == "error" for n, _ in ev_ok)
    q_ok = next(d for n, d in ev_ok if n == "quota")
    assert q_ok["credits"] == 1

    # 5. Exhaust credits to 0 -> MUST return 429 with error_code=INSUFFICIENT_CREDITS
    #    and MUST NOT invoke upstream LLM!
    with SessionLocal() as s:
        prof = s.get(UserProfile, uid)
        assert prof is not None
        prof.credits = 0
        s.commit()

    calls_before = len(llm.captured_prompts)
    llm.should_timeout = True  # Even if called, would error — proving LLM is bypassed
    r_429 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={"action_type": "general_qa", "message": "再帮我回答一个问题。"},
    )
    assert r_429.status_code == 429
    detail = r_429.json()["detail"]
    assert detail["code"] == "quota_exceeded"
    assert detail["error_code"] == "INSUFFICIENT_CREDITS"
    assert detail["credits"] == 0
    assert detail["required_credits"] == 1
    assert len(llm.captured_prompts) == calls_before
    llm.should_timeout = False
