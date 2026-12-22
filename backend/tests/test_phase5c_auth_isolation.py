"""Offline multi-user JWT auth & strict data isolation tests (Phase 5C)."""

from __future__ import annotations

import io
import uuid
from collections.abc import Generator
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.recommendations import get_reranker_provider
from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.auth import DEMO_EMAIL, DEMO_PASSWORD
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import Job
from backend.app.services.email_service import get_email_sender
from backend.tests._auth_test_helpers import FakeEmailSender, register_verified_user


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


def _build_docx_bytes(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph("专业技能")
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture()
def auth_client() -> Generator[dict[str, Any], None, None]:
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

    fake_sender = FakeEmailSender()
    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_email_sender] = lambda: fake_sender
    app.dependency_overrides[get_resume_embedding_provider] = lambda: None
    app.dependency_overrides[get_reranker_provider] = lambda: None

    with SessionLocal() as s:
        job = Job(
            id=uuid.uuid4(),
            title="后端研发实习生",
            company_name="隔离测试科技有限公司",
            city="重庆",
            category="Backend",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="熟悉 Python 和 FastAPI。",
            description_chunks=[{"chunk_id": "c1", "text": "熟悉 Python 和 FastAPI。"}],
            is_active=True,
        )
        s.add(job)
        s.commit()
        job_id = str(job.id)

    with TestClient(app) as client:
        yield {
            "client": client,
            "job_id": job_id,
            "SessionLocal": SessionLocal,
            "email_sender": fake_sender,
        }

    app.dependency_overrides.clear()
    engine.dispose()


def test_auth_me_requires_valid_bearer_token(auth_client: dict[str, Any]) -> None:
    client: TestClient = auth_client["client"]
    assert client.get("/api/auth/me").status_code == 401
    assert (
        client.get("/api/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"}).status_code
        == 401
    )
    assert (
        client.get("/api/resumes", headers={"Authorization": "Bearer bad-token"}).status_code
        == 401
    )


def test_multi_user_isolation_onboarding_and_shared_interviews(
    auth_client: dict[str, Any],
) -> None:
    client: TestClient = auth_client["client"]
    job_id: str = auth_client["job_id"]

    # 1. User A registers -> onboarding_completed=False, credits=10
    reg_a = register_verified_user(
        client,
        auth_client["email_sender"],
        "alice@swu.edu.cn",
        "PasswordA123",
        nickname="Alice",
    )
    assert reg_a.status_code == 200
    data_a = reg_a.json()
    token_a = data_a["access_token"]
    headers_a = {"Authorization": f"Bearer {token_a}"}
    assert data_a["user"]["onboarding_completed"] is False
    assert data_a["user"]["credits"] == 10
    assert data_a["user"]["free_daily_advanced_remaining"] == 1

    # Duplicate email returns 409 on send-code & register
    dup = client.post(
        "/api/auth/register",
        json={"email": "alice@swu.edu.cn", "password": "PasswordA123", "code": "000000"},
    )
    assert dup.status_code == 409

    # User A uploads a resume & saves contact card & completes onboarding
    up_a = client.post(
        "/api/resumes/upload",
        headers=headers_a,
        files={
            "file": (
                "alice_cv.docx",
                _build_docx_bytes("Python FastAPI PostgreSQL"),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"version_label": "Alice 后端版"},
    )
    assert up_a.status_code == 200
    resume_a_id = up_a.json()["id"]

    prof_a = client.post(
        "/api/profile/onboarding/complete",
        headers=headers_a,
        json={
            "education_level": "硕士",
            "graduation_cohort": "2027",
            "target_cities": ["重庆"],
            "contact_name": "艾丽丝",
            "contact_email": "alice@swu.edu.cn",
        },
    )
    assert prof_a.status_code == 200
    assert prof_a.json()["onboarding_completed"] is True
    assert prof_a.json()["contact_name"] == "艾丽丝"

    # User A creates a Copilot search session
    sess_res = client.post(
        "/api/copilot/chat/stream",
        headers=headers_a,
        json={"action_type": "search", "message": "找重庆岗位", "search_patch": {"city": "重庆"}},
    )
    assert sess_res.status_code == 200
    session_a_id = None
    for block in sess_res.text.strip().split("\n\n"):
        if "event: done" in block:
            for line in block.splitlines():
                if line.startswith("data:"):
                    import json

                    session_a_id = json.loads(line[5:].strip())["session_id"]
    assert session_a_id is not None, sess_res.text

    # User A shares an interview question (Phase 5I: enters pending review, 0 instant credits)
    q_res = client.post(
        "/api/companies/questions",
        headers=headers_a,
        json={
            "company_name": "隔离测试科技有限公司",
            "job_title": "后端研发实习生",
            "interview_round": "first",
            "question_type": "fundamentals",
            "question_text": "请说明数据库连接池大小如何影响高并发接口吞吐量？",
            "answer_hint": "可从排队延迟与数据库上下文切换成本分析。",
        },
    )
    assert q_res.status_code == 200
    assert q_res.json()["question"]["status"] == "pending"
    assert q_res.json()["credits_awarded"] == 0
    # 10 initial - 1 credit for Copilot search session = 9
    assert q_res.json()["current_credits"] == 9

    # Simulate admin approval so the question becomes published (+2 credits) for shared visibility check
    from backend.app.models.community import CompanyInterviewQuestion
    from backend.app.models.user import UserProfile

    q_id = uuid.UUID(q_res.json()["question"]["id"])
    alice_id = uuid.UUID(data_a["user"]["id"])
    with auth_client["SessionLocal"]() as s:
        q_row = s.get(CompanyInterviewQuestion, q_id)
        p_row = s.get(UserProfile, alice_id)
        assert q_row is not None and p_row is not None
        q_row.status = "published"
        q_row.credits_awarded = 2
        p_row.credits = int(p_row.credits) + 2
        s.commit()

    # 2. User B registers -> completely isolated from User A
    reg_b = register_verified_user(
        client,
        auth_client["email_sender"],
        "bob@swu.edu.cn",
        "PasswordB123",
        nickname="Bob",
    )
    assert reg_b.status_code == 200
    data_b = reg_b.json()
    headers_b = {"Authorization": f"Bearer {data_b['access_token']}"}
    assert data_b["user"]["onboarding_completed"] is False
    assert data_b["user"]["credits"] == 10
    assert data_b["user"]["contact_name"] is None

    # Bob has 0 resumes and CANNOT access/activate/patch/delete Alice's resume
    assert client.get("/api/resumes", headers=headers_b).json()["total"] == 0
    assert client.get(f"/api/resumes/{resume_a_id}", headers=headers_b).status_code == 404
    assert (
        client.post(f"/api/resumes/{resume_a_id}/activate", headers=headers_b).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/resumes/{resume_a_id}",
            headers=headers_b,
            json={"version_label": "越权篡改"},
        ).status_code
        == 404
    )
    assert client.delete(f"/api/resumes/{resume_a_id}", headers=headers_b).status_code == 404

    # Bob CANNOT use Alice's resume_id for recommendations or match evidence
    assert (
        client.post(
            "/api/recommendations",
            headers=headers_b,
            json={"resume_id": resume_a_id},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/recommendations/{job_id}/evidence?resume_id={resume_a_id}",
            headers=headers_b,
        ).status_code
        == 404
    )

    # Bob CANNOT inspect Alice's Copilot session
    assert (
        client.get(f"/api/copilot/sessions/{session_a_id}", headers=headers_b).status_code
        == 404
    )

    # Alice saves a job, Bob cannot remove Alice's favorite, Alice can remove her own
    assert (
        client.post(
            "/api/feedback",
            headers=headers_a,
            json={"job_id": job_id, "action": "saved"},
        ).status_code
        == 200
    )
    assert client.get("/api/favorites", headers=headers_a).json()["total"] == 1
    del_by_bob = client.delete(f"/api/favorites/{job_id}", headers=headers_b)
    assert del_by_bob.status_code == 200
    assert del_by_bob.json()["removed"] is False
    assert client.get("/api/favorites", headers=headers_a).json()["total"] == 1
    del_by_alice = client.delete(f"/api/favorites/{job_id}", headers=headers_a)
    assert del_by_alice.status_code == 200
    assert del_by_alice.json()["removed"] is True
    assert del_by_alice.json()["remaining_favorites"] == 0
    assert client.get("/api/favorites", headers=headers_a).json()["total"] == 0

    # Shared public interview question bank IS visible to Bob
    comp_b = client.get("/api/companies/detail?name=隔离测试科技有限公司", headers=headers_b)
    assert comp_b.status_code == 200
    assert comp_b.json()["interview_question_count"] == 1
    assert "数据库连接池大小" in comp_b.json()["interview_questions"][0]["question_text"]

    # 3. User A logs in again -> onboarding_completed, profile, resume & credits persist
    login_a = client.post(
        "/api/auth/login",
        json={"email": "alice@swu.edu.cn", "password": "PasswordA123"},
    )
    assert login_a.status_code == 200
    me_a = login_a.json()["user"]
    assert me_a["onboarding_completed"] is True
    assert me_a["education_level"] == "硕士"
    assert me_a["contact_name"] == "艾丽丝"
    # 9 after Copilot search + 2 approved interview question reward = 11
    assert me_a["credits"] == 11
    assert (
        client.get(
            "/api/resumes",
            headers={"Authorization": f"Bearer {login_a.json()['access_token']}"},
        ).json()["total"]
        == 1
    )

    # 4. Demo account logs in smoothly
    demo_login = client.post(
        "/api/auth/login",
        json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD},
    )
    assert demo_login.status_code == 200
    assert demo_login.json()["user"]["email"] == DEMO_EMAIL


def test_register_personal_outlook_email_and_validation_errors(
    auth_client: dict[str, Any],
) -> None:
    client: TestClient = auth_client["client"]

    # Standard personal email + empty optional nickname succeeds
    ok = register_verified_user(
        client,
        auth_client["email_sender"],
        "someoneasd2007@outlook.com",
        "Password123",
        nickname="",
    )
    assert ok.status_code == 200
    assert ok.json()["user"]["email"] == "someoneasd2007@outlook.com"
    assert ok.json()["user"]["nickname"] == "someoneasd2007"

    # Duplicate personal email returns readable 409 Chinese detail
    dup = client.post(
        "/api/auth/register",
        json={
            "email": "someoneasd2007@outlook.com",
            "password": "Password123",
            "code": "000000",
        },
    )
    assert dup.status_code == 409
    assert "该邮箱已注册" in dup.json()["detail"]

    # Too-short password returns structured Pydantic 422 array
    short_pw = client.post(
        "/api/auth/register",
        json={"email": "newuser@outlook.com", "password": "123", "code": "000000"},
    )
    assert short_pw.status_code == 422
    assert isinstance(short_pw.json()["detail"], list)
