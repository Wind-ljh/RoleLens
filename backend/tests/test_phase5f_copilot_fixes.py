"""Offline regression tests for Phase 5F: auto-intent search, single-source match score,
Qwen-only enable_thinking=False, timeout config, and interview_sprint fast routing.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Generator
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

from backend.app.api.recommendations import get_reranker_provider
from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import Job, JobEmbedding, JobSource, JobSourceLink
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.skill import JobSkill, Skill
from backend.app.services.copilot.llm_provider import (
    OpenAICompatibleCopilotLLM,
    build_chat_payload,
    get_copilot_llm_provider,
    resolve_model_chain,
)
from backend.app.services.retriever import BM25IndexManager, get_bm25_manager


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


def _unit_vec(idx: int) -> list[float]:
    v = [0.0] * 1024
    v[idx % 1024] = 1.0
    return v


class _RecordingStreamMockLLM:
    def __init__(self) -> None:
        self.stream_calls: list[tuple[str, str]] = []
        self.json_calls: list[tuple[str, str]] = []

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
        self.json_calls.append((action_type or "", user_prompt))
        return {
            "items": [
                {
                    "rank": i,
                    "topic": f"必考题 {i}",
                    "risk_level": "high" if i <= 2 else "medium",
                    "source_hint": "岗位核心考察点",
                    "prep_action": "结合项目亮点说明方案取舍；补充评测验证细节",
                }
                for i in range(1, 6)
            ]
        }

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
        self.stream_calls.append((action_type or "", user_prompt))
        yield "1. 重点补齐 Kubernetes 与服务监控基础；"
        yield "2. 结合现有 Python/FastAPI 项目补充压测验证。"


def _make_settings(**overrides: Any) -> Settings:
    params: dict[str, Any] = {
        "_env_file": None,
        "LLM_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "LLM_API_KEY": "sk-test-phase5f-secret-do-not-log-123456",
        "LLM_MODEL": "qwen3.7-plus",
        "LLM_MODEL_DEFAULT": "qwen3.7-plus",
        "LLM_MODEL_ADVANCED": "qwen4-max",
        "LLM_MODEL_WRITING": "kimi-k3.1-pro",
        "LLM_FALLBACK_MODELS": "qwen3.7-plus,qwen4-max,kimi-k3.1-pro",
    }
    params.update(overrides)
    return Settings(**params)


@pytest.fixture()
def env5f() -> Generator[dict[str, Any], None, None]:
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

    llm = _RecordingStreamMockLLM()
    bm25_mgr = BM25IndexManager()
    fake_sender = FakeEmailSender()
    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_copilot_llm_provider] = lambda: llm
    app.dependency_overrides[get_bm25_manager] = lambda: bm25_mgr
    app.dependency_overrides[get_reranker_provider] = lambda: None
    app.dependency_overrides[get_resume_embedding_provider] = lambda: None
    app.dependency_overrides[get_settings] = lambda: _make_settings()
    app.dependency_overrides[get_email_sender] = lambda: fake_sender

    now = datetime.now(timezone.utc)
    with SessionLocal() as s:
        sk_py = Skill(id=uuid.uuid4(), canonical_name="Python", domain="CS/AI")
        sk_fa = Skill(id=uuid.uuid4(), canonical_name="FastAPI", domain="CS/AI")
        sk_k8s = Skill(id=uuid.uuid4(), canonical_name="Kubernetes", domain="CS/AI")
        s.add_all([sk_py, sk_fa, sk_k8s])
        s.flush()

        job_ids: list[str] = []
        companies = [
            ("AI Infra 工程师", "星辰智能", "上海", "负责大模型推理服务，熟悉 Python、FastAPI、Kubernetes。"),
            ("后端研发实习生", "云舟科技", "重庆", "使用 Python 与 FastAPI 开发微服务接口。"),
            ("全栈工程师", "清禾数字", "成都", "构建前后端平台，熟悉 Python 与 React。"),
            ("数据工程实习生", "蓝鲸数据", "北京", "构建数据管道，熟悉 Python 与 SQL。"),
            ("算法应用工程师", "明镜实验室", "杭州", "搭建智能问答系统，熟悉 Python 与 LangGraph。"),
        ]
        for idx, (title, company, city, desc_text) in enumerate(companies):
            job = Job(
                id=uuid.uuid4(),
                title=title,
                company_name=company,
                city=city,
                category="AI",
                source_type="single_job",
                extraction_status="extracted",
                description_clean=desc_text,
                description_chunks=[{"chunk_id": "c1", "text": desc_text}],
                published_at=now,
                is_active=True,
            )
            src = JobSource(
                id=uuid.uuid4(),
                source_platform="v2ex_jobs",
                source_channel="jobs",
                external_job_id=f"5f-{idx}",
                url=f"https://example.com/jobs/{idx}",
                url_hash=f"u-5f-{idx}",
                raw_title=title,
                raw_content=desc_text,
                content_hash=f"c-5f-{idx}",
                published_at=now,
            )
            s.add_all([job, src])
            s.flush()
            s.add(JobSourceLink(job_id=job.id, source_id=src.id, is_primary=True))
            s.add(
                JobSkill(
                    job_id=job.id,
                    skill_id=sk_py.id,
                    raw_skill_name="Python",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                )
            )
            if idx == 0:
                s.add_all(
                    [
                        JobSkill(
                            job_id=job.id,
                            skill_id=sk_fa.id,
                            raw_skill_name="FastAPI",
                            requirement_type="mandatory",
                            is_required=True,
                            verification_status="verified",
                        ),
                        JobSkill(
                            job_id=job.id,
                            skill_id=sk_k8s.id,
                            raw_skill_name="Kubernetes",
                            requirement_type="mandatory",
                            is_required=True,
                            verification_status="verified",
                        ),
                    ]
                )
            job_ids.append(str(job.id))
        s.commit()

    with TestClient(app) as client:
        reg = register_verified_user(
            client,
            fake_sender,
            "phase5f_user@qq.com",
            "Password123!",
            nickname="Phase5F",
        )
        assert reg.status_code == 200, reg.text
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        client.patch(
            "/api/profile",
            headers=headers,
            json={"target_cities": ["上海"], "target_categories": ["AI"]},
        )
        # Seed active resume directly in DB so test doesn't depend on binary parsers
        me_id = uuid.UUID(reg.json()["user"]["id"])
        with SessionLocal() as s:
            resume = Resume(
                id=uuid.uuid4(),
                user_id=me_id,
                file_name="cv_5f.pdf",
                file_type="pdf",
                file_hash="a" * 64,
                version_label="AI 实习版",
                is_active=True,
                resume_chunks=[
                    {
                        "chunk_id": "r1",
                        "section": "skills",
                        "text": "熟练使用 Python、FastAPI 构建大模型推理与后端接口服务。",
                    }
                ],
                parsed_profile={"extracted_skills": ["Python", "FastAPI"]},
            )
            s.add(resume)
            s.commit()
            resume_id = str(resume.id)

        yield {
            "client": client,
            "headers": headers,
            "llm": llm,
            "session_factory": SessionLocal,
            "job_ids": job_ids,
            "resume_id": resume_id,
        }

    app.dependency_overrides.clear()
    engine.dispose()


def test_search_extracts_tencent_and_returns_zero_result_with_relax_chips(
    env5f: dict[str, Any],
) -> None:
    client: TestClient = env5f["client"]
    headers: dict[str, str] = env5f["headers"]
    resume_id: str = env5f["resume_id"]

    res = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "auto",
            "resume_id": resume_id,
            "message": "帮我再找找腾讯的岗位有没有",
        },
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)
    done = next(d for n, d in events if n == "done")
    assert done["action_type"] == "search"

    card = next(d for n, d in events if n == "card")
    assert card["card_type"] == "zero_result"
    assert card["total_matched"] == 0
    assert card["current_context"]["keyword"] == "腾讯"
    assert "腾讯" in card["message"]
    labels = [opt["label"] for opt in card["relaxation_options"]]
    assert any("关键词" in lb for lb in labels)
    assert any("Python" in lb or "FastAPI" in lb for lb in labels)


def test_auto_intent_routes_knowledge_gap_to_skill_gap_and_streams(
    env5f: dict[str, Any],
) -> None:
    client: TestClient = env5f["client"]
    headers: dict[str, str] = env5f["headers"]
    llm: _RecordingStreamMockLLM = env5f["llm"]
    resume_id: str = env5f["resume_id"]

    res = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "auto",
            "resume_id": resume_id,
            "message": "告诉我我还需要补齐哪些知识",
        },
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)
    event_names = [n for n, _ in events]
    assert "error" not in event_names, events
    done = next(d for n, d in events if n == "done")
    assert done["action_type"] == "skill_gap"
    streamed = "".join(d["text"] for n, d in events if n == "delta")
    assert "Kubernetes" in streamed
    assert any(act == "skill_gap" for act, _ in llm.stream_calls)


def test_single_source_of_truth_match_score_consistent_across_all_endpoints(
    env5f: dict[str, Any],
) -> None:
    client: TestClient = env5f["client"]
    headers: dict[str, str] = env5f["headers"]
    SessionLocal = env5f["session_factory"]
    resume_id: str = env5f["resume_id"]
    target_job_id: str = env5f["job_ids"][0]

    def _assert_all_equal(stage_label: str) -> None:
        rec = client.post(
            "/api/recommendations",
            headers=headers,
            json={"resume_id": resume_id, "top_k": 10},
        )
        assert rec.status_code == 200, rec.text
        all_items = rec.json()["primary_items"] + rec.json()["gated_out_items"]
        rec_item = next(it for it in all_items if it["job_id"] == target_job_id)

        ev = client.get(
            f"/api/recommendations/{target_job_id}/evidence",
            headers=headers,
            params={"resume_id": resume_id},
        )
        assert ev.status_code == 200, ev.text
        ev_score = ev.json()["score_breakdown"]

        cp = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={
                "action_type": "job_diagnose",
                "job_id": target_job_id,
                "resume_id": resume_id,
                "message": "解读匹配分",
            },
        )
        assert cp.status_code == 200
        cp_events = _parse_sse(cp.text)
        cp_card = next(d for n, d in cp_events if n == "card")

        assert rec_item["match_score"] == ev_score["match_score"], stage_label
        assert rec_item["score_breakdown"]["s_semantic"] == ev_score["s_semantic"], stage_label
        assert cp_card["match_percent"] == round(rec_item["match_score"] * 100), stage_label

    # Scenario 1: No embeddings present (lexical deterministic fallback)
    _assert_all_equal("without_embeddings")

    # Scenario 2: 1024-d embeddings present on both resume & job
    with SessionLocal() as s:
        s.add(
            ResumeEmbedding(
                resume_id=uuid.UUID(resume_id),
                chunk_id="outbound_summary",
                section_type="outbound",
                model_name="BAAI/bge-m3",
                embedding=_unit_vec(0),
            )
        )
        s.add(
            JobEmbedding(
                job_id=uuid.UUID(target_job_id),
                embedding_type="full",
                chunk_id="full",
                chunk_text="AI Infra",
                model_name="BAAI/bge-m3",
                embedding=_unit_vec(0),
            )
        )
        s.commit()

    _assert_all_equal("with_embeddings")


@pytest.mark.asyncio
async def test_enable_thinking_only_injected_for_qwen_and_timeout_config_applied(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="jobpilot.copilot.llm")
    cfg = _make_settings()
    assert cfg.copilot_llm_connect_timeout_seconds == 10.0
    assert cfg.copilot_llm_read_timeout_seconds >= 90.0
    assert resolve_model_chain("interview_sprint", cfg) == [
        "qwen3.7-plus",
        "qwen4-max",
        "kimi-k3.1-pro",
    ]

    # Direct payload helper assertions
    qwen_p = build_chat_payload(
        model="qwen3.7-plus",
        system_prompt="s",
        user_prompt="u",
        temperature=0.2,
        stream=True,
        max_tokens=700,
    )
    assert qwen_p.get("enable_thinking") is False
    assert qwen_p["max_tokens"] == 700

    kimi_p = build_chat_payload(
        model="kimi-k3.1-pro",
        system_prompt="s",
        user_prompt="u",
        temperature=0.2,
        stream=True,
        max_tokens=900,
    )
    assert "enable_thinking" not in kimi_p

    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        if body["model"] == "qwen3.7-plus":
            return httpx.Response(
                429, json={"error": {"message": "rate limit"}}
            )
        if body["model"] == "qwen4-max":
            sse = (
                'data: {"choices":[{"delta":{"content":"{\\"items\\":[{\\"rank\\":1,"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"\\"topic\\":\\"并发控制\\",\\"risk_level\\":\\"high\\",\\"source_hint\\":\\"高频\\",\\"prep_action\\":\\"结合项目讲解\\"}]}"}}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse.encode("utf-8"),
            )
        # Cover letter hits kimi-k3.1-pro first
        sse_kimi = (
            'data: {"choices":[{"delta":{"content":"{\\"subject_template\\":\\"应聘\\",\\"body\\":\\"您好\\"}"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=sse_kimi.encode("utf-8"),
        )

    client = OpenAICompatibleCopilotLLM(
        cfg, transport=httpx.MockTransport(handler)
    )
    assert client.connect_timeout == 10.0
    assert client.read_timeout >= 90.0

    # interview_sprint -> tries qwen3.7-plus (429) -> falls back to qwen4-max (streamed JSON)
    sprint_out = await client.generate_json(
        system_prompt="sys",
        user_prompt="usr",
        model_chain=resolve_model_chain("interview_sprint", cfg),
        action_type="interview_sprint",
        max_tokens=1100,
    )
    assert sprint_out["items"][0]["topic"] == "并发控制"

    # cover_letter -> hits kimi-k3.1-pro directly (must NOT contain enable_thinking)
    cl_out = await client.generate_json(
        system_prompt="sys",
        user_prompt="usr",
        model_chain=resolve_model_chain("cover_letter", cfg),
        action_type="cover_letter",
        max_tokens=900,
    )
    assert cl_out["subject_template"] == "应聘"

    by_model = {p["model"]: p for p in captured_payloads}
    assert by_model["qwen3.7-plus"].get("enable_thinking") is False
    assert by_model["qwen4-max"].get("enable_thinking") is False
    assert "enable_thinking" not in by_model["kimi-k3.1-pro"]
    assert "ttft_ms=" in caplog.text
    assert "total_ms=" in caplog.text
    assert cfg.llm_api_key not in caplog.text
