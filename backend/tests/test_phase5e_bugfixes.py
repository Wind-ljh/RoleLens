"""Offline regression tests for Phase 5E end-to-end integration bug fixes."""

from __future__ import annotations

import io
import json
import uuid
from collections.abc import AsyncIterator, Generator
from datetime import datetime, timezone
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.auth import DEMO_EMAIL, DEMO_PASSWORD
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import Job, JobSource, JobSourceLink
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.skill import JobSkill, Skill
from backend.app.services.copilot.llm_provider import get_copilot_llm_provider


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


def _build_docx_bytes(skills_text: str) -> bytes:
    doc = Document()
    doc.add_paragraph("专业技能")
    doc.add_paragraph(skills_text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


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


class _StubCopilotLLM:
    def __init__(self) -> None:
        self.last_user_prompt: str = ""

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        self.last_user_prompt = user_prompt
        if "突击清单" in system_prompt:
            return {
                "items": [
                    {
                        "rank": i,
                        "topic": f"核心备考主题 {i}",
                        "risk_level": "high" if i <= 2 else "medium",
                        "source_hint": "结合岗位原文与简历推断",
                        "prep_action": f"复习要点 {i}",
                    }
                    for i in range(1, 6)
                ]
            }
        return {
            "subject_template": "应聘信 - {{CANDIDATE_NAME}}",
            "body": "您好，我是{{CANDIDATE_NAME}}，邮箱{{CONTACT_EMAIL}}。",
        }

    async def stream_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
        model: str | None = None,
    ) -> AsyncIterator[str]:
        self.last_user_prompt = user_prompt
        yield "该岗位属于公开招聘公告，"
        yield "建议重点核对具体岗位要求与截止时间。"


@pytest.fixture()
def env() -> Generator[dict[str, Any], None, None]:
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

    llm = _StubCopilotLLM()
    fake_sender = FakeEmailSender()
    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_copilot_llm_provider] = lambda: llm
    app.dependency_overrides[get_resume_embedding_provider] = lambda: None
    app.dependency_overrides[get_email_sender] = lambda: fake_sender

    now = datetime.now(timezone.utc)
    with SessionLocal() as s:
        skill_py = Skill(id=uuid.uuid4(), canonical_name="Python", domain="CS/AI")
        skill_pg = Skill(id=uuid.uuid4(), canonical_name="PostgreSQL", domain="CS/AI")
        skill_fa = Skill(id=uuid.uuid4(), canonical_name="FastAPI", domain="CS/AI")
        s.add_all([skill_py, skill_pg, skill_fa])
        s.flush()

        # Job A: standard AI job with verified skills (no HR email)
        job_a = Job(
            id=uuid.uuid4(),
            title="AI Infra 工程师",
            company_name="星辰智能",
            city="上海",
            category="AI",
            source_type="single_job",
            extraction_status="extracted",
            degree_requirement="本科",
            graduation_cohort="2027",
            description_clean="负责推理服务优化，要求熟练掌握 Python、FastAPI 与 PostgreSQL。",
            description_chunks=[
                {
                    "chunk_id": "c1",
                    "text": "负责推理服务优化，要求熟练掌握 Python、FastAPI 与 PostgreSQL。",
                }
            ],
            extracted_payload={
                "hard_requirements": {
                    "degree": {
                        "raw_value": "本科",
                        "evidence": {"status": "verified", "chunk_id": "c1"},
                    }
                }
            },
            published_at=now,
            is_active=True,
        )
        s.add(job_a)
        s.flush()
        s.add_all(
            [
                JobSkill(
                    job_id=job_a.id,
                    skill_id=skill_py.id,
                    raw_skill_name="Python",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                ),
                JobSkill(
                    job_id=job_a.id,
                    skill_id=skill_fa.id,
                    raw_skill_name="FastAPI",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                ),
                JobSkill(
                    job_id=job_a.id,
                    skill_id=skill_pg.id,
                    raw_skill_name="PostgreSQL",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                ),
            ]
        )

        # Job B: campus announcement (company_name=None, empty skills, description_chunks=None, with HR email)
        job_b = Job(
            id=uuid.uuid4(),
            title="泸州职业技术学院2026年春季人才岗位需求补充公告",
            company_name=None,
            city=None,
            category=None,
            source_type="campus_announcement",
            extraction_status="pending",
            description_clean="诚聘专任教师与行政岗位，简历请投递至人事处邮箱 Lzyrsc001@vip.163.com。",
            description_chunks=None,
            published_at=now,
            is_active=True,
        )
        src_b = JobSource(
            id=uuid.uuid4(),
            source_platform="swu_cqbys",
            source_channel="campus",
            external_job_id="campus-bugfix-1",
            url="https://swu.cqbys.com/campus/view/id/999999",
            url_hash="hash-bugfix-1",
            raw_title=job_b.title,
            content_hash="chash-bugfix-1",
            published_at=now,
            raw_content="<p>诚聘专任教师</p>",
        )
        s.add_all([job_b, src_b])
        s.flush()
        s.add(JobSourceLink(job_id=job_b.id, source_id=src_b.id, is_primary=True))
        s.commit()
        job_a_id = str(job_a.id)
        job_b_id = str(job_b.id)

    with TestClient(app) as client:
        reg = register_verified_user(
            client,
            fake_sender,
            "bugfix_user@qq.com",
            "Password123!",
            nickname="BugfixUser",
        )
        assert reg.status_code == 200, reg.text
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        yield {
            "client": client,
            "headers": headers,
            "session_factory": SessionLocal,
            "llm": llm,
            "job_a_id": job_a_id,
            "job_b_id": job_b_id,
        }

    app.dependency_overrides.clear()
    engine.dispose()


def test_bug1_resume_upload_activates_and_patch_invalidates_embedding_and_updates_score(
    env: dict[str, Any],
) -> None:
    client: TestClient = env["client"]
    headers: dict[str, str] = env["headers"]
    SessionLocal = env["session_factory"]
    job_a_id: str = env["job_a_id"]

    # Upload first resume (no matching CS skills)
    r1 = client.post(
        "/api/resumes/upload",
        headers=headers,
        files={
            "file": (
                "v1.docx",
                _build_docx_bytes("熟悉 Office 办公软件与基础文档排版。"),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"version_label": "v1"},
    )
    assert r1.status_code == 200, r1.text
    r1_id = r1.json()["id"]
    assert r1.json()["is_active"] is True

    # Seed a stale ResumeEmbedding row for r1 to verify PATCH invalidates it
    with SessionLocal() as s:
        s.add(
            ResumeEmbedding(
                resume_id=uuid.UUID(r1_id),
                chunk_id="outbound_summary",
                section_type="outbound",
                model_name="stale-model",
                embedding=[0.01] * 1024,
            )
        )
        s.commit()

    rec_before = client.post(
        "/api/recommendations",
        headers=headers,
        json={"resume_id": r1_id, "top_k": 10},
    )
    assert rec_before.status_code == 200, rec_before.text
    all_before = (
        rec_before.json()["primary_items"] + rec_before.json()["gated_out_items"]
    )
    score_before = next(it for it in all_before if it["job_id"] == job_a_id)[
        "score_breakdown"
    ]

    # Patch r1 chunks with Python, FastAPI, PostgreSQL
    patched = client.patch(
        f"/api/resumes/{r1_id}",
        headers=headers,
        json={
            "resume_chunks": [
                {
                    "chunk_id": "r1",
                    "section": "skills",
                    "text": "熟练掌握 Python、FastAPI 与 PostgreSQL 数据库开发。",
                }
            ]
        },
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["vectorized"] is False

    with SessionLocal() as s:
        stale_rows = s.execute(
            select(ResumeEmbedding).where(
                ResumeEmbedding.resume_id == uuid.UUID(r1_id)
            )
        ).scalars().all()
        assert stale_rows == []

    rec_after = client.post(
        "/api/recommendations",
        headers=headers,
        json={"resume_id": r1_id, "top_k": 10},
    )
    assert rec_after.status_code == 200, rec_after.text
    all_after = (
        rec_after.json()["primary_items"] + rec_after.json()["gated_out_items"]
    )
    score_after = next(it for it in all_after if it["job_id"] == job_a_id)[
        "score_breakdown"
    ]
    assert score_after["s_skill"] > score_before["s_skill"]
    assert score_after["match_score"] > score_before["match_score"]

    # Upload second resume and verify auto-activation + old deactivation
    r2 = client.post(
        "/api/resumes/upload",
        headers=headers,
        files={
            "file": (
                "v2.docx",
                _build_docx_bytes("熟练掌握 Python、FastAPI、PostgreSQL。"),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"version_label": "v2"},
    )
    assert r2.status_code == 200, r2.text
    r2_id = r2.json()["id"]
    listed = client.get("/api/resumes", headers=headers).json()["items"]
    status_map = {it["id"]: it["is_active"] for it in listed}
    assert status_map[r2_id] is True
    assert status_map[r1_id] is False


def test_bug2_job_diagnose_handles_campus_announcement_without_error(
    env: dict[str, Any],
) -> None:
    client: TestClient = env["client"]
    headers: dict[str, str] = env["headers"]
    llm: _StubCopilotLLM = env["llm"]
    job_b_id: str = env["job_b_id"]

    up = client.post(
        "/api/resumes/upload",
        headers=headers,
        files={
            "file": (
                "cv.docx",
                _build_docx_bytes("熟悉 Python 与教学科研工作。"),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert up.status_code == 200

    res = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={
            "action_type": "job_diagnose",
            "job_id": job_b_id,
            "message": "帮我解读这个高校公告岗位。",
        },
    )
    assert res.status_code == 200
    events = _parse_sse(res.text)
    event_names = [name for name, _ in events]
    assert "error" not in event_names, events
    assert "delta" in event_names
    assert "card" in event_names
    assert "done" in event_names
    card = next(data for name, data in events if name == "card")
    assert card["card_type"] == "job_diagnose"
    assert card["job_id"] == job_b_id
    assert "公开招聘公告" in "".join(
        data["text"] for name, data in events if name == "delta"
    )
    assert "Lzyrsc001@vip.163.com" not in llm.last_user_prompt


def test_bug3_interview_sprint_supports_job_id_only_and_placeholder_company(
    env: dict[str, Any],
) -> None:
    client: TestClient = env["client"]
    headers: dict[str, str] = env["headers"]
    job_b_id: str = env["job_b_id"]

    for company_arg in (None, "目标公司"):
        res = client.post(
            "/api/copilot/chat/stream",
            headers=headers,
            json={
                "action_type": "interview_sprint",
                "job_id": job_b_id,
                "company_name": company_arg,
                "message": "生成面试突击包",
            },
        )
        assert res.status_code == 200
        events = _parse_sse(res.text)
        event_names = [name for name, _ in events]
        assert "error" not in event_names, events
        card = next(data for name, data in events if name == "card")
        assert card["card_type"] == "interview_sprint"
        assert "泸州职业技术学院" in card["company_name"]
        assert card["company_name"] != "目标公司"
        assert len(card["items"]) == 5


def test_bug4_cover_letter_strictly_binds_job_metadata_and_recipient_email(
    env: dict[str, Any],
) -> None:
    client: TestClient = env["client"]
    headers: dict[str, str] = env["headers"]
    job_a_id: str = env["job_a_id"]
    job_b_id: str = env["job_b_id"]

    up = client.post(
        "/api/resumes/upload",
        headers=headers,
        files={
            "file": (
                "cv.docx",
                _build_docx_bytes("熟悉 Python 与 FastAPI。"),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert up.status_code == 200

    res_a = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={"action_type": "cover_letter", "job_id": job_a_id, "message": "写自荐信"},
    )
    assert res_a.status_code == 200
    events_a = _parse_sse(res_a.text)
    assert "error" not in [n for n, _ in events_a], events_a
    card_a = next(d for n, d in events_a if n == "card")
    assert card_a["job_id"] == job_a_id
    assert card_a["job_title"] == "AI Infra 工程师"
    assert card_a["company_name"] == "星辰智能"
    assert card_a["recipient_email"] is None

    res_b = client.post(
        "/api/copilot/chat/stream",
        headers=headers,
        json={"action_type": "cover_letter", "job_id": job_b_id, "message": "写自荐信"},
    )
    assert res_b.status_code == 200
    events_b = _parse_sse(res_b.text)
    assert "error" not in [n for n, _ in events_b], events_b
    card_b = next(d for n, d in events_b if n == "card")
    assert card_b["job_id"] == job_b_id
    assert card_b["job_title"] == "泸州职业技术学院2026年春季人才岗位需求补充公告"
    assert card_b["recipient_email"] == "Lzyrsc001@vip.163.com"
