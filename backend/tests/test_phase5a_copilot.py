"""Offline unit tests for Phase 5A Copilot Agent, Daily Free Quota Engine, and SSE streaming."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Generator
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.auth import shanghai_today
from backend.app.core.config import get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.community import CompanyInterviewQuestion
from backend.app.models.job import Job, JobSource, JobSourceLink
from backend.app.models.resume import Resume
from backend.app.models.skill import JobSkill, Skill
from backend.app.models.user import UserProfile
from backend.app.schemas.copilot import CopilotChatRequest
from backend.app.services.copilot import orchestrator, tools
from backend.app.services.copilot.llm_provider import (
    CopilotLLMError,
    CopilotLLMTimeoutError,
    get_copilot_llm_provider,
)
from worker.pipelines.dedup import normalize_company_name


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


class _RecordingMockLLM:
    def __init__(self, *, json_reply: dict[str, Any] | None = None, text_chunks: list[str] | None = None) -> None:
        self.json_reply = json_reply or {}
        self.text_chunks = text_chunks or ["这是一个测试回复。"]
        self.captured_prompts: list[tuple[str, str]] = []
        self.json_queue: list[dict[str, Any]] = []

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        self.captured_prompts.append((system_prompt, user_prompt))
        if self.json_queue:
            return self.json_queue.pop(0)
        return self.json_reply

    async def stream_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[str]:
        self.captured_prompts.append((system_prompt, user_prompt))
        for ch in self.text_chunks:
            yield ch


class _TimeoutMockLLM:
    async def generate_json(self, **kwargs: Any) -> dict[str, Any]:
        raise CopilotLLMTimeoutError("模拟超时，本次未扣除点数。")

    async def stream_text(self, **kwargs: Any) -> AsyncIterator[str]:
        raise CopilotLLMTimeoutError("模拟超时，本次未扣除点数。")
        yield ""  # pragma: no cover


class _FailingMockLLM:
    async def generate_json(self, **kwargs: Any) -> dict[str, Any]:
        raise CopilotLLMError("模拟上游 503，本次未扣除点数。")

    async def stream_text(self, **kwargs: Any) -> AsyncIterator[str]:
        raise CopilotLLMError("模拟上游 503，本次未扣除点数。")
        yield ""  # pragma: no cover


@pytest.fixture()
def env_ctx() -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    mock_llm = _RecordingMockLLM()

    def _override_db() -> Generator[_AsyncSqliteAdapter, None, None]:
        db = SessionLocal()
        try:
            yield _AsyncSqliteAdapter(db)
        finally:
            db.close()

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_copilot_llm_provider] = lambda: mock_llm

    with SessionLocal() as seed_db:
        user = UserProfile(
            id=uuid.uuid4(),
            username="copilot_tester",
            email="tester@jobpilot.local",
            education_level="本科",
            graduation_cohort="2027届",
            target_cities=["重庆"],
            target_categories=["AI"],
            plan_tier="free",
            credits=5,
            daily_llm_calls=0,
            free_daily_advanced_used=0,
            daily_quota_reset_date=shanghai_today(),
        )
        seed_db.add(user)

        resume = Resume(
            id=uuid.uuid4(),
            user_id=user.id,
            file_name="resume_v1.pdf",
            file_type="pdf",
            file_hash="a" * 64,
            version_label="AI Agent 实习版",
            is_active=True,
            resume_chunks=[
                {
                    "chunk_id": "r1",
                    "section": "skills",
                    "text": "熟悉 Python、FastAPI、PostgreSQL、Docker。",
                },
                {
                    "chunk_id": "r2",
                    "section": "projects",
                    "text": "主导开发校内文档问答系统，使用 Python 与 LangGraph 实现检索增强，响应延迟降低 20%。",
                },
            ],
            parsed_profile={"extracted_skills": ["Python", "FastAPI", "PostgreSQL", "Docker", "LangGraph"]},
        )
        seed_db.add(resume)

        now = datetime.now(timezone.utc)
        job = Job(
            id=uuid.uuid4(),
            title="AI Agent 研发实习生",
            company_name="星辰智能",
            city="重庆",
            category="AI",
            source_type="single_job",
            extraction_status="extracted",
            employment_type="实习",
            description_clean="负责 Python 和 LangGraph 智能体开发，熟练使用 Redis 与 Kubernetes 加分。",
            description_chunks=[
                {"chunk_id": "c1", "text": "负责 Python 和 LangGraph 智能体开发，熟练使用 Redis 与 Kubernetes 加分。"}
            ],
            is_active=True,
            published_at=now - timedelta(days=1),
        )
        seed_db.add(job)
        seed_db.flush()

        # Two sources for the same job to verify M:N anti-inflation COUNT(DISTINCT jobs.id)
        src1 = JobSource(
            id=uuid.uuid4(),
            source_platform="swu_cqbys",
            source_channel="campus",
            external_job_id="swu-1",
            url="https://example.com/1",
            url_hash="1" * 64,
            raw_title=job.title,
            raw_content=job.description_clean,
            content_hash="c1" + "0" * 62,
            published_at=now - timedelta(days=1),
        )
        src2 = JobSource(
            id=uuid.uuid4(),
            source_platform="v2ex_jobs",
            source_channel="jobs",
            external_job_id="v2-1",
            url="https://example.com/2",
            url_hash="2" * 64,
            raw_title=job.title,
            raw_content=job.description_clean,
            content_hash="c2" + "0" * 62,
            published_at=now - timedelta(days=2),
        )
        seed_db.add_all([src1, src2])
        seed_db.flush()
        seed_db.add_all([
            JobSourceLink(job_id=job.id, source_id=src1.id, is_primary=True),
            JobSourceLink(job_id=job.id, source_id=src2.id, is_primary=False),
        ])

        sk_redis = Skill(id=uuid.uuid4(), canonical_name="Redis", domain="infra", aliases=[])
        sk_py = Skill(id=uuid.uuid4(), canonical_name="Python", domain="lang", aliases=[])
        seed_db.add_all([sk_redis, sk_py])
        seed_db.flush()
        seed_db.add(
            JobSkill(
                job_id=job.id,
                skill_id=sk_redis.id,
                raw_skill_name="Redis",
                requirement_type="mandatory",
                is_required=True,
                verification_status="verified",
                verification_tier=1,
            )
        )
        seed_db.add(
            JobSkill(
                job_id=job.id,
                skill_id=sk_py.id,
                raw_skill_name="Python",
                requirement_type="mandatory",
                is_required=True,
                verification_status="verified",
                verification_tier=1,
            )
        )

        # Second job in Chengdu, older
        job2 = Job(
            id=uuid.uuid4(),
            title="后端研发实习生",
            company_name="星辰智能",
            city="成都",
            category="Backend",
            source_type="single_job",
            extraction_status="extracted",
            employment_type="实习",
            description_clean="要求熟悉 Redis 与分布式缓存。",
            description_chunks=[{"chunk_id": "c1", "text": "要求熟悉 Redis 与分布式缓存。"}],
            is_active=True,
            published_at=now - timedelta(days=10),
        )
        seed_db.add(job2)
        seed_db.flush()
        seed_db.add(
            JobSkill(
                job_id=job2.id,
                skill_id=sk_redis.id,
                raw_skill_name="Redis",
                requirement_type="mandatory",
                is_required=True,
                verification_status="verified",
                verification_tier=1,
            )
        )

        # Interview question for sprint/mock testing
        q1 = CompanyInterviewQuestion(
            id=uuid.uuid4(),
            user_id=user.id,
            company_name="星辰智能",
            normalized_company_name=normalize_company_name("星辰智能"),
            job_title="AI Agent 实习生",
            interview_round="first",
            question_type="project",
            question_text="请解释你在文档问答系统中如何降低幻觉率？",
            answer_hint="可从引用校验与检索排序展开",
            question_hash="q" * 64,
            status="published",
        )
        seed_db.add(q1)
        seed_db.commit()

        ctx = {
            "user_id": user.id,
            "resume_id": resume.id,
            "job_id": job.id,
            "job2_id": job2.id,
            "question_id": q1.id,
            "sk_redis_id": sk_redis.id,
            "SessionLocal": SessionLocal,
            "mock_llm": mock_llm,
        }

    with TestClient(app) as client:
        ctx["client"] = client
        yield ctx

    app.dependency_overrides.clear()
    engine.dispose()


def test_daily_free_quota_priority_cross_day_reset_and_429(env_ctx: dict[str, Any]) -> None:
    client: TestClient = env_ctx["client"]
    uid = str(env_ctx["user_id"])
    headers = {"X-User-Id": uid}
    mock_llm: _RecordingMockLLM = env_ctx["mock_llm"]
    mock_llm.json_reply = {
        "items": [
            {
                "original_text": "使用 Python 与 LangGraph 实现检索增强",
                "suggested_text": "基于 Python 与 LangGraph 构建检索增强流程",
                "matched_jd_evidence": "负责 Python 和 LangGraph 智能体开发",
                "reason": "贴合岗位职责表述",
            }
        ]
    }

    # Initial profile exposes free_daily_advanced_remaining == 1
    p0 = client.get("/api/profile", headers=headers)
    assert p0.status_code == 200
    assert p0.json()["free_daily_advanced_remaining"] == 1
    assert p0.json()["credits"] == 5

    # 1st advanced call consumes FREE 1/1; credits remain 5
    r1 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "tailor_resume",
            "job_id": str(env_ctx["job_id"]),
            "resume_id": str(env_ctx["resume_id"]),
            "message": "帮我针对性优化",
        },
    )
    assert r1.status_code == 200
    ev1 = dict(_parse_sse(r1.text))
    assert ev1["quota"]["used_free_daily_quota"] is True
    assert ev1["quota"]["credits"] == 5
    assert ev1["quota"]["free_daily_advanced_remaining"] == 0

    # 2nd advanced call same Shanghai day deducts credits (cover_letter cost=1)
    mock_llm.json_reply = {
        "subject_template": "应聘 AI Agent 实习生 - {{CANDIDATE_NAME}}",
        "body": "您好，我是{{CANDIDATE_NAME}}，邮箱{{CONTACT_EMAIL}}，电话{{CONTACT_PHONE}}。",
    }
    r2 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "cover_letter",
            "job_id": str(env_ctx["job_id"]),
            "resume_id": str(env_ctx["resume_id"]),
            "message": "写一封自荐信",
        },
    )
    assert r2.status_code == 200
    ev2 = dict(_parse_sse(r2.text))
    assert ev2["quota"]["used_free_daily_quota"] is False
    assert ev2["quota"]["credits"] == 4
    assert ev2["quota"]["free_daily_advanced_remaining"] == 0

    # Simulate crossing Asia/Shanghai midnight -> auto-reset free 1/1 and daily_llm_calls
    SessionLocal = env_ctx["SessionLocal"]
    with SessionLocal() as s:
        u = s.get(UserProfile, env_ctx["user_id"])
        u.daily_quota_reset_date = shanghai_today() - timedelta(days=1)
        s.commit()

    p_reset = client.get("/api/profile", headers=headers)
    assert p_reset.status_code == 200
    assert p_reset.json()["free_daily_advanced_remaining"] == 1
    assert p_reset.json()["daily_llm_calls"] == 0

    # Exhaust both free trial and credits -> structured 429 with +2 / +5 guidance
    with SessionLocal() as s:
        u = s.get(UserProfile, env_ctx["user_id"])
        u.free_daily_advanced_used = 1
        u.credits = 1  # tailor_resume requires 2
        s.commit()

    r_429 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "tailor_resume",
            "job_id": str(env_ctx["job_id"]),
            "resume_id": str(env_ctx["resume_id"]),
            "message": "再改一次",
        },
    )
    assert r_429.status_code == 429
    detail = r_429.json()["detail"]
    assert detail["code"] == "quota_exceeded"
    assert "+2" in detail["message"]
    assert "+5" in detail["message"]

    # Balance must remain untouched (no negative deduction)
    with SessionLocal() as s:
        u = s.get(UserProfile, env_ctx["user_id"])
        assert u.credits == 1


def test_upstream_failure_and_timeout_zero_charge(env_ctx: dict[str, Any]) -> None:
    client: TestClient = env_ctx["client"]
    headers = {"X-User-Id": str(env_ctx["user_id"])}

    # Timeout on free advanced trial -> error SSE, free quota stays 1, credits stay 5
    app.dependency_overrides[get_copilot_llm_provider] = lambda: _TimeoutMockLLM()
    r_to = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "tailor_resume",
            "job_id": str(env_ctx["job_id"]),
            "resume_id": str(env_ctx["resume_id"]),
            "message": "优化简历",
        },
    )
    assert r_to.status_code == 200
    evs = _parse_sse(r_to.text)
    assert any(name == "error" for name, _ in evs)
    assert not any(name == "quota" for name, _ in evs)

    p1 = client.get("/api/profile", headers=headers).json()
    assert p1["free_daily_advanced_remaining"] == 1
    assert p1["credits"] == 5

    # HTTP/upstream error on paid credits call -> error SSE, credits untouched
    SessionLocal = env_ctx["SessionLocal"]
    with SessionLocal() as s:
        u = s.get(UserProfile, env_ctx["user_id"])
        u.free_daily_advanced_used = 1
        s.commit()

    app.dependency_overrides[get_copilot_llm_provider] = lambda: _FailingMockLLM()
    r_fail = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "cover_letter",
            "job_id": str(env_ctx["job_id"]),
            "resume_id": str(env_ctx["resume_id"]),
            "message": "写自荐信",
        },
    )
    assert r_fail.status_code == 200
    evs2 = _parse_sse(r_fail.text)
    assert any(name == "error" and p.get("code") == "upstream_unavailable" for name, p in evs2)
    p2 = client.get("/api/profile", headers=headers).json()
    assert p2["credits"] == 5


class _ReadPhaseAdapter(_AsyncSqliteAdapter):
    """Exercise real ORM detach/reset; stub just the PostgreSQL XID check."""

    has_xid = False

    @property
    def sync_session(self) -> Session:
        return self._sync

    def get_bind(self) -> Any:
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def scalar(self, stmt: Any) -> bool:
        assert "pg_current_xact_id_if_assigned() IS NULL" in str(stmt)
        return not self.has_xid

    async def reset(self) -> None:
        self._sync.reset()


@pytest.mark.asyncio
async def test_read_release_preserves_pending_flushed_and_explicit_work(env_ctx: dict[str, Any]) -> None:
    with env_ctx["SessionLocal"]() as s:
        db = _ReadPhaseAdapter(s)
        user = s.get(UserProfile, env_ctx["user_id"])
        user.credits = 1
        await tools._release_tool_reads(db)
        assert user in s.dirty
        s.flush()
        db.has_xid = True
        await tools._release_tool_reads(db)
        assert s.in_transaction() and user in s
        s.rollback()
        db.has_xid = False
        with s.begin():
            assert s.get(UserProfile, env_ctx["user_id"]).credits == 5
            await tools._release_tool_reads(db)
            assert s.in_transaction()


@pytest.mark.asyncio
async def test_model_wait_releases_reads_and_mock_turn_can_still_save(env_ctx: dict[str, Any]) -> None:
    with env_ctx["SessionLocal"]() as s:
        db = _ReadPhaseAdapter(s)

        class Model:
            async def generate_json(self, **kwargs: Any) -> dict[str, str]:
                assert not s.in_transaction()
                return {"interviewer_prompt": "请继续"}

            async def stream_text(self, **kwargs: Any) -> AsyncIterator[str]:
                assert not s.in_transaction()
                yield "匹配分析"

        sid = None
        for action in ("job_diagnose", "mock_interview", "mock_interview"):
            user = s.get(UserProfile, env_ctx["user_id"])
            req = CopilotChatRequest(action_type=action, session_id=sid, job_id=env_ctx["job_id"])
            stream = orchestrator.stream_copilot_events(
                db=db, user=user, settings=get_settings(), req=req, llm=Model(),
                cost_credits=1, is_advanced=False, count_daily_llm=False,
            )
            events = dict(_parse_sse("".join([frame async for frame in stream])))
            assert "done" in events, events
            sid = events["done"]["session_id"]
        assert events["card"]["round"] == 2
        assert s.get(UserProfile, env_ctx["user_id"]).credits == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_stream_deadline_keepalive_and_disconnect_cleanup(
    env_ctx: dict[str, Any], monkeypatch: pytest.MonkeyPatch, disconnect: bool,
) -> None:
    monkeypatch.setattr(orchestrator, "_KEEPALIVE_INTERVAL_SECONDS", 0.01)
    cfg = get_settings().model_copy(update={"copilot_llm_timeout_seconds": 0.15})
    closed = asyncio.Event()

    class Stalled:
        async def stream_text(self, **kwargs: Any) -> AsyncIterator[str]:
            try:
                yield "首段"
                await asyncio.Event().wait()
            finally:
                closed.set()

    with env_ctx["SessionLocal"]() as s:
        user = s.get(UserProfile, env_ctx["user_id"])
        stream = orchestrator.stream_copilot_events(
            db=_ReadPhaseAdapter(s), user=user, settings=cfg, llm=Stalled(),
            req=CopilotChatRequest(action_type="general_qa", message="求职建议"),
            cost_credits=1, is_advanced=False, count_daily_llm=True,
        )
        async with asyncio.timeout(2):
            assert "event: status" in await anext(stream)
            frame = await anext(stream)
            while "event: status" in frame:
                frame = await anext(stream)
            assert "首段" in frame
            assert "已用时" in await anext(stream)
            if disconnect:
                await stream.aclose()
            else:
                events = dict(_parse_sse("".join([frame async for frame in stream])))
                assert events["error"]["code"] == "upstream_timeout"
                assert not {"done", "quota"}.intersection(events)
        assert closed.is_set()
        profile = s.get(UserProfile, env_ctx["user_id"])
        assert (profile.credits, profile.daily_llm_calls) == (5, 0)


def test_zero_result_probe_and_three_state_partial_patch(env_ctx: dict[str, Any]) -> None:
    client: TestClient = env_ctx["client"]
    headers = {"X-User-Id": str(env_ctx["user_id"])}

    # Combine filters producing 0 hits (Shanghai + AI + 3 days)
    r_zero = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "search",
            "message": "找上海近 3 天 AI 岗位",
            "search_patch": {
                "city": "上海",
                "category": "AI",
                "published_within_days": 3,
            },
        },
    )
    assert r_zero.status_code == 200
    evs = dict(_parse_sse(r_zero.text))
    card = evs["card"]
    assert card["card_type"] == "zero_result"
    session_id = evs["done"]["session_id"]

    # Relaxing city yields 1 distinct job (despite 2 job_sources linked to job1!)
    by_field = {opt["field"]: opt["resulting_count"] for opt in card["relaxation_options"]}
    assert by_field["city"] == 1
    assert by_field["category"] == 0

    # Stored SearchContext MUST keep all 3 filters intact (no silent dropping)
    sess = client.get(f"/api/copilot/sessions/{session_id}", headers=headers).json()
    assert sess["search_context"]["city"] == "上海"
    assert sess["search_context"]["category"] == "AI"
    assert sess["search_context"]["published_within_days"] == 3
    v1 = sess["version"]

    # 3-state Partial Patch: explicitly set published_within_days=null, omit city/category
    r_patch = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "action_type": "search",
            "message": "放宽发布时间限制",
            "search_patch": {"published_within_days": None},
        },
    )
    assert r_patch.status_code == 200
    sess2 = client.get(f"/api/copilot/sessions/{session_id}", headers=headers).json()
    assert sess2["search_context"]["city"] == "上海"
    assert sess2["search_context"]["category"] == "AI"
    assert sess2["search_context"]["published_within_days"] is None
    assert sess2["version"] == v1 + 1


@pytest.mark.parametrize("months, expected", [(None, 2), (3, 1)])
def test_zero_result_batches_skill_and_relaxation_counts(
    env_ctx: dict[str, Any], months: int | None, expected: int,
) -> None:
    with env_ctx["SessionLocal"]() as s:
        for key, status in (("job_id", "verified"), ("job2_id", "unverified")):
            s.get(Job, env_ctx[key]).extracted_payload = {
                "hard_requirements": {
                    "min_internship_months": {"raw_value": "6", "evidence": {"status": status}}
                }
            }
        s.get(Resume, env_ctx["resume_id"]).parsed_profile = {
            "extracted_skills": ["MISS", "", "Redis", "实习", "星辰"]
        }
        s.commit()
        engine = s.get_bind()

    queries = []

    def capture(_conn: Any, _cursor: Any, sql: str, *_args: Any) -> None:
        queries.append(sql)

    headers = {"X-User-Id": str(env_ctx["user_id"])}
    event.listen(engine, "before_cursor_execute", capture)
    try:
        resp = env_ctx["client"].post(
            "/api/copilot/chat/stream", headers=headers,
            json={"action_type": "search", "search_patch": {
                "keyword": "miss", "job_type": "intern", "published_within_days": 30,
                "max_internship_months": months,
            }},
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    events = dict(_parse_sse(resp.text))
    chips = events["card"]["relaxation_options"]
    assert chips[0]["apply_patch"] == {"keyword": None}
    assert chips[0]["resulting_count"] == expected
    assert [(c["apply_patch"], c["resulting_count"]) for c in chips[-2:]] == [
        ({"keyword": "Redis"}, expected), ({"keyword": "实习"}, expected),
    ]
    assert sum("FROM jobs" in sql for sql in queries) == 2
    assert not any("embeddings" in sql for sql in queries)

    # Applying the advertised patch must reproduce the exact count and ordering.
    relaxed = env_ctx["client"].post(
        "/api/copilot/chat/stream", headers=headers,
        json={"action_type": "search", "session_id": events["done"]["session_id"],
              "search_patch": chips[0]["apply_patch"]},
    )
    card = dict(_parse_sse(relaxed.text))["card"]
    assert card["total_matched"] == expected
    assert [item["job_id"] for item in card["items"]] == [
        str(env_ctx["job_id"]), str(env_ctx["job2_id"])
    ][-expected:]


def test_anti_fabrication_and_cover_letter_pii_isolation(env_ctx: dict[str, Any]) -> None:
    client: TestClient = env_ctx["client"]
    headers = {"X-User-Id": str(env_ctx["user_id"])}
    mock_llm: _RecordingMockLLM = env_ctx["mock_llm"]

    # Set isolated delivery contact card
    up = client.patch(
        "/api/profile",
        headers=headers,
        json={
            "contact_name": "张明远",
            "contact_email": "zhangmy@swu.edu.cn",
            "contact_phone": "13812345678",
        },
    )
    assert up.status_code == 200
    assert up.json()["contact_name"] == "张明远"

    # Fabricated skill (Kubernetes) + fabricated metric (85%) MUST be blocked
    mock_llm.json_reply = {
        "items": [
            {
                "original_text": "主导开发校内文档问答系统，使用 Python 与 LangGraph 实现检索增强，响应延迟降低 20%。",
                "suggested_text": "主导 Kubernetes 集群架构设计，结合 Python 与 LangGraph 将响应延迟降低 85%。",
                "matched_jd_evidence": "熟练使用 Kubernetes",
                "reason": "夸大测试",
            },
            {
                "original_text": "使用 Python 与 LangGraph 实现检索增强，响应延迟降低 20%。",
                "suggested_text": "基于 Python 与 LangGraph 搭建文档问答检索流程，响应延迟降低 20%。",
                "matched_jd_evidence": "负责 Python 和 LangGraph 智能体开发",
                "reason": "忠实改写",
            },
        ]
    }
    r_diff = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "tailor_resume",
            "job_id": str(env_ctx["job_id"]),
            "resume_id": str(env_ctx["resume_id"]),
            "message": "请改写项目经历",
        },
    )
    assert r_diff.status_code == 200
    card = dict(_parse_sse(r_diff.text))["card"]
    assert card["all_checks_passed"] is False
    bad_item, good_item = card["items"][0], card["items"][1]
    assert bad_item["fact_check_passed"] is False
    assert any("kubernetes" in t.lower() for t in bad_item["blocked_terms"])
    assert "85%" in bad_item["blocked_terms"]
    assert good_item["fact_check_passed"] is True

    # Secondary cover letter re-polish MUST scrub contact info before hitting LLM
    mock_llm.captured_prompts.clear()
    mock_llm.json_reply = {
        "subject_template": "应聘 AI Agent 实习生 - {{CANDIDATE_NAME}}",
        "body": "您好，我是张明远，邮箱 zhangmy@swu.edu.cn，电话 13812345678，具备 Python 经验。",
    }
    r_cl = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "cover_letter",
            "job_id": str(env_ctx["job_id"]),
            "resume_id": str(env_ctx["resume_id"]),
            "draft_text": "您好，我是张明远，请联系 zhangmy@swu.edu.cn 或 13812345678。",
            "message": "帮我润色得更专业",
        },
    )
    assert r_cl.status_code == 200
    # Assert ZERO real contact PII leaked into outbound LLM prompt
    joined_prompt = "\n".join(u for _, u in mock_llm.captured_prompts)
    assert "张明远" not in joined_prompt
    assert "zhangmy@swu.edu.cn" not in joined_prompt
    assert "13812345678" not in joined_prompt

    cl_card = dict(_parse_sse(r_cl.text))["card"]
    assert "{{CANDIDATE_NAME}}" in cl_card["body"]
    assert "{{CONTACT_EMAIL}}" in cl_card["body"]
    assert "{{CONTACT_PHONE}}" in cl_card["body"]
    assert "张明远" not in cl_card["body"]


def test_mock_interview_hard_cap_sprint_and_silence_gate(env_ctx: dict[str, Any]) -> None:
    client: TestClient = env_ctx["client"]
    headers = {"X-User-Id": str(env_ctx["user_id"])}
    mock_llm: _RecordingMockLLM = env_ctx["mock_llm"]

    # Silence Gate: only 2 valid jobs seeded so far -> MUST stay silent
    sg_silent = client.get(
        f"/api/copilot/skill-gap?resume_id={env_ctx['resume_id']}", headers=headers
    )
    assert sg_silent.status_code == 200
    assert sg_silent.json()["triggered"] is False

    # Seed a 3rd valid job requiring Redis (absent from resume) -> triggers!
    SessionLocal = env_ctx["SessionLocal"]
    with SessionLocal() as s:
        job3 = Job(
            id=uuid.uuid4(),
            title="AI 平台后端实习生",
            company_name="星辰智能",
            city="重庆",
            category="AI",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="必须熟悉 Redis 缓存设计。",
            description_chunks=[{"chunk_id": "c1", "text": "必须熟悉 Redis 缓存设计。"}],
            is_active=True,
            published_at=datetime.now(timezone.utc),
        )
        s.add(job3)
        s.flush()
        s.add(
            JobSkill(
                job_id=job3.id,
                skill_id=env_ctx["sk_redis_id"],
                raw_skill_name="Redis",
                requirement_type="mandatory",
                is_required=True,
                verification_status="verified",
                verification_tier=1,
            )
        )
        s.commit()

    sg_on = client.get(
        f"/api/copilot/skill-gap?resume_id={env_ctx['resume_id']}", headers=headers
    )
    assert sg_on.status_code == 200
    sg_data = sg_on.json()
    assert sg_data["triggered"] is True
    assert any(it["skill_name"] == "Redis" for it in sg_data["items"])

    # Mock Interview hard cap at 3 rounds
    mock_llm.json_queue = [
        {"interviewer_prompt": "你是如何构造评测集来衡量幻觉率的？"},
        {"interviewer_prompt": "如果引用片段与模型回答轻微改写冲突怎么处理？"},
        {
            "score": 84,
            "strengths": ["项目链路清晰", "有量化指标意识"],
            "missed_points": ["缺少离线回归集规模说明"],
            "summary": "整体表现稳健，补齐评测细节会更出彩。",
        },
    ]
    sid: str | None = None
    for rnd in (1, 2, 3):
        r = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={
                "session_id": sid,
                "action_type": "mock_interview",
                "question_id": str(env_ctx["question_id"]),
                "message": f"这是我第 {rnd} 轮回答。",
            },
        )
        assert r.status_code == 200
        evs = dict(_parse_sse(r.text))
        sid = evs["done"]["session_id"]
        card = evs["card"]
        assert card["round"] == rnd
        if rnd < 3:
            assert card["is_final"] is False
        else:
            assert card["is_final"] is True
            assert card["score"] == 84
            assert len(card["missed_points"]) == 1

    # Round 4 MUST NOT call LLM again and returns already_completed=True
    calls_before = len(mock_llm.captured_prompts)
    r4 = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "session_id": sid,
            "action_type": "mock_interview",
            "message": "我想继续第 4 轮",
        },
    )
    assert r4.status_code == 200
    assert len(mock_llm.captured_prompts) == calls_before
    card4 = dict(_parse_sse(r4.text))["card"]
    assert card4["already_completed"] is True
    assert card4["is_final"] is True

    # Interview Sprint pack + zero jargon check
    mock_llm.json_reply = {
        "items": [
            {
                "rank": 1,
                "topic": "文档问答幻觉校验机制",
                "risk_level": "high",
                "source_hint": "来自星辰智能一面真题",
                "prep_action": "准备 1 分钟核心链路讲解",
            }
        ]
    }
    r_sp = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "interview_sprint",
            "company_name": "星辰智能",
            "resume_id": str(env_ctx["resume_id"]),
            "message": "生成突击包",
        },
    )
    assert r_sp.status_code == 200
    raw_sse = r_sp.text
    for banned in ("S_base", "Tier 1", "chunk_id", "Silence Gate", "录用概率"):
        assert banned not in raw_sse
    assert dict(_parse_sse(raw_sse))["card"]["question_count_used"] >= 1
