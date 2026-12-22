"""Offline tests for Phase 5I: 3-item feedback whitelist, admin RBAC, unlimited quota, and atomic dual-track review."""

from __future__ import annotations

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

from backend.app.core.config import Settings, get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.community import ProductFeedback
from backend.app.models.user import UserProfile
from backend.app.services.copilot.llm_provider import get_copilot_llm_provider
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


class _StubLLMProvider:
    async def stream_text(self, *args: Any, **kwargs: Any) -> AsyncIterator[str]:
        yield "管理员无限额度测试回复"

    async def complete_json(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"items": []}

    async def complete_text(self, *args: Any, **kwargs: Any) -> str:
        return "管理员无限额度测试回复"


def _make_test_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        ADMIN_EMAILS=" Admin@JobPilot.Edu.Cn , second.admin@example.com ",
        FREE_DAILY_LLM_QUOTA=20,
        FREE_DAILY_ADVANCED_QUOTA=1,
        ALLOW_DEMO_FALLBACK=False,
    )


@pytest.fixture()
def admin_env() -> Generator[dict[str, Any], None, None]:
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

    test_settings = _make_test_settings()
    fake_sender = FakeEmailSender()
    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_copilot_llm_provider] = lambda: _StubLLMProvider()
    app.dependency_overrides[get_email_sender] = lambda: fake_sender

    with TestClient(app) as client:
        yield {
            "client": client,
            "SessionLocal": SessionLocal,
            "settings": test_settings,
            "email_sender": fake_sender,
        }

    app.dependency_overrides.clear()
    engine.dispose()


def _register_and_headers(
    client: TestClient,
    sender: FakeEmailSender,
    email: str,
    password: str = "SafePass123",
    nickname: str = "测试用户",
) -> tuple[dict[str, str], dict[str, Any]]:
    resp = register_verified_user(
        client, sender, email, password, nickname=nickname
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return {"Authorization": f"Bearer {body['access_token']}"}, body["user"]


def test_feedback_three_item_whitelist_and_legacy_history(admin_env: dict[str, Any]) -> None:
    client: TestClient = admin_env["client"]
    SessionLocal = admin_env["SessionLocal"]
    headers, user = _register_and_headers(
        client, admin_env["email_sender"], "student1@example.com"
    )

    # Allowed 3 categories succeed
    for cat in ("bug_report", "feature_request", "other"):
        r = client.post(
            "/api/support-feedback",
            headers=headers,
            json={
                "category": cat,
                "details": f"这是类别为 {cat} 的一条合法长度测试反馈描述内容。",
            },
        )
        assert r.status_code == 200
        assert r.json()["category"] == cat
        assert r.json()["status"] == "pending"

    # Removed legacy categories rejected on submit (422)
    for removed in ("ux_feedback", "billing_credits"):
        r = client.post(
            "/api/support-feedback",
            headers=headers,
            json={
                "category": removed,
                "details": f"这是已移除类别 {removed} 的提交请求，应该被拒绝。",
            },
        )
        assert r.status_code == 422

    # Inject legacy DB rows directly -> still readable via /mine
    user_uuid = uuid.UUID(user["id"])
    with SessionLocal() as s:
        s.add(
            ProductFeedback(
                user_id=user_uuid,
                category="ux_feedback",
                details="历史遗留的使用体验反馈记录，应保持可读取兼容。",
                status="pending",
                credits_awarded=0,
            )
        )
        s.add(
            ProductFeedback(
                user_id=user_uuid,
                category="billing_credits",
                details="历史遗留的点数与额度反馈记录，应保持可读取兼容。",
                status="approved",
                credits_awarded=5,
                admin_note="已处理并补充点数",
            )
        )
        s.commit()

    mine = client.get("/api/support-feedback/mine", headers=headers)
    assert mine.status_code == 200
    cats = {item["category"] for item in mine.json()["items"]}
    assert {"bug_report", "feature_request", "other", "ux_feedback", "billing_credits"} <= cats
    legacy_row = next(
        it for it in mine.json()["items"] if it["category"] == "billing_credits"
    )
    assert legacy_row["admin_reply"] == "已处理并补充点数"


def test_admin_auto_sync_forbids_client_role_and_grants_unlimited_quota(
    admin_env: dict[str, Any],
) -> None:
    client: TestClient = admin_env["client"]
    SessionLocal = admin_env["SessionLocal"]

    # Client cannot self-assign role on register (extra="forbid" -> 422)
    bad_reg = client.post(
        "/api/auth/register",
        json={
            "email": "hacker@example.com",
            "password": "Password123",
            "code": "123456",
            "role": "admin",
        },
    )
    assert bad_reg.status_code == 422

    # Register matching ADMIN_EMAILS (case-insensitive) -> auto-promoted to admin
    admin_headers, admin_user = _register_and_headers(
        client, admin_env["email_sender"], "admin@jobpilot.edu.cn", nickname="站点管理员"
    )
    assert admin_user["role"] == "admin"
    assert admin_user["is_unlimited"] is True

    me = client.get("/api/auth/me", headers=admin_headers)
    assert me.status_code == 200
    assert me.json()["role"] == "admin"
    assert me.json()["is_unlimited"] is True

    prof = client.get("/api/profile", headers=admin_headers)
    assert prof.status_code == 200
    assert prof.json()["role"] == "admin"
    assert prof.json()["is_unlimited"] is True

    # Client cannot mutate role via PATCH /api/profile
    reg_headers, _ = _register_and_headers(
        client, admin_env["email_sender"], "normal@example.com"
    )
    bad_patch = client.patch(
        "/api/profile", headers=reg_headers, json={"role": "admin"}
    )
    assert bad_patch.status_code == 422

    # Exhaust admin profile quotas completely (daily_llm_calls=25, credits=0, free_daily_advanced_used=1)
    admin_uid = uuid.UUID(admin_user["id"])
    with SessionLocal() as s:
        p = s.get(UserProfile, admin_uid)
        assert p is not None
        p.daily_llm_calls = 25
        p.credits = 0
        p.free_daily_advanced_used = 1
        s.commit()

    # Admin calls Copilot basic action -> succeeds (200), never 429, counters untouched
    sse_resp = client.post(
        "/api/copilot/chat/stream",
        headers=admin_headers,
        json={"action_type": "general_qa", "message": "你好，请简要介绍自己"},
    )
    assert sse_resp.status_code == 200
    assert "event: quota" in sse_resp.text
    assert '"is_unlimited": true' in sse_resp.text
    assert "event: done" in sse_resp.text

    # Admin calls advanced skill_gap study plan (usually costs 1 credit) -> still succeeds, 0 deducted
    sse_adv = client.post(
        "/api/copilot/chat/stream",
        headers=admin_headers,
        json={
            "action_type": "skill_gap",
            "message": "帮我看看我还缺什么技能",
            "include_study_plan": True,
        },
    )
    assert sse_adv.status_code == 200
    assert "event: done" in sse_adv.text

    with SessionLocal() as s:
        p_after = s.get(UserProfile, admin_uid)
        assert p_after is not None
        assert p_after.credits == 0
        assert p_after.daily_llm_calls == 25
        assert p_after.free_daily_advanced_used == 1


def test_admin_rbac_and_atomic_dual_track_review(admin_env: dict[str, Any]) -> None:
    client: TestClient = admin_env["client"]
    admin_headers, _ = _register_and_headers(
        client, admin_env["email_sender"], "admin@jobpilot.edu.cn", nickname="管理员"
    )
    user_headers, user_info = _register_and_headers(
        client, admin_env["email_sender"], "alice@example.com", nickname="爱丽丝"
    )
    assert user_info["role"] == "user"
    assert user_info["is_unlimited"] is False

    # Unauthenticated -> 401
    assert client.get("/api/admin/pending-summary").status_code == 401

    # Non-admin -> 403 on all admin routes
    assert client.get("/api/admin/pending-summary", headers=user_headers).status_code == 403
    assert client.get("/api/admin/feedbacks", headers=user_headers).status_code == 403
    assert client.get("/api/admin/interview-submissions", headers=user_headers).status_code == 403
    fake_id = str(uuid.uuid4())
    assert (
        client.post(
            f"/api/admin/feedbacks/{fake_id}/review",
            headers=user_headers,
            json={"decision": "approve"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/admin/interview-submissions/{fake_id}/review",
            headers=user_headers,
            json={"decision": "approve"},
        ).status_code
        == 403
    )

    # Alice starts with 10 credits
    assert client.get("/api/profile", headers=user_headers).json()["credits"] == 10

    # Alice submits 2 feedbacks
    fb1 = client.post(
        "/api/support-feedback",
        headers=user_headers,
        json={"category": "feature_request", "details": "希望面试题库支持按难度排序筛选功能。"},
    ).json()
    fb2 = client.post(
        "/api/support-feedback",
        headers=user_headers,
        json={"category": "other", "details": "这是一条用于测试驳回路径的普通反馈内容。"},
    ).json()

    # Alice submits 2 interview questions -> both enter pending, 0 instant credits, hidden from public company detail
    iq1 = client.post(
        "/api/companies/questions",
        headers=user_headers,
        json={
            "company_name": "未来科技",
            "job_title": "AI 工程师实习生",
            "interview_round": "first",
            "question_type": "project",
            "question_text": "请详细介绍你在大模型 RAG 检索中如何做混合召回与重排评估？",
            "answer_hint": "结合 bm25s 与 pgvector 说明指标对比",
        },
    ).json()
    iq2 = client.post(
        "/api/companies/questions",
        headers=user_headers,
        json={
            "company_name": "未来科技",
            "job_title": "后端开发实习生",
            "interview_round": "second",
            "question_type": "fundamentals",
            "question_text": "PostgreSQL 的索引膨胀如何检测并在不停机情况下安全修复？",
        },
    ).json()
    assert iq1["question"]["status"] == "pending"
    assert iq1["credits_awarded"] == 0
    assert iq2["question"]["status"] == "pending"
    assert client.get("/api/profile", headers=user_headers).json()["credits"] == 10
    assert (
        client.get("/api/companies/detail", params={"name": "未来科技"}).json()[
            "interview_question_count"
        ]
        == 0
    )

    # Admin sees pending summary = 2 + 2 = 4
    summary = client.get("/api/admin/pending-summary", headers=admin_headers).json()
    assert summary["pending_feedback_count"] == 2
    assert summary["pending_interview_count"] == 2
    assert summary["total_pending"] == 4

    # Track A: Approve fb1 -> +5 credits (10 -> 15), repeat -> 409 (still 15)
    r_fb_ok = client.post(
        f"/api/admin/feedbacks/{fb1['id']}/review",
        headers=admin_headers,
        json={"decision": "approve", "admin_reply": "非常好的建议，已排期！"},
    )
    assert r_fb_ok.status_code == 200
    assert r_fb_ok.json()["status"] == "approved"
    assert r_fb_ok.json()["rewarded_credits"] == 5
    assert r_fb_ok.json()["submitter_credits"] == 15
    assert r_fb_ok.json()["admin_reply"] == "非常好的建议，已排期！"

    r_fb_dup = client.post(
        f"/api/admin/feedbacks/{fb1['id']}/review",
        headers=admin_headers,
        json={"decision": "approve"},
    )
    assert r_fb_dup.status_code == 409
    assert client.get("/api/profile", headers=user_headers).json()["credits"] == 15

    # Track A: Reject fb2 -> 0 credits (still 15)
    r_fb_rej = client.post(
        f"/api/admin/feedbacks/{fb2['id']}/review",
        headers=admin_headers,
        json={"decision": "reject", "admin_reply": "信息不足，暂不采纳"},
    )
    assert r_fb_rej.status_code == 200
    assert r_fb_rej.json()["status"] == "rejected"
    assert r_fb_rej.json()["rewarded_credits"] == 0
    assert r_fb_rej.json()["submitter_credits"] == 15

    # Track B: Approve iq1 -> +2 credits (15 -> 17), published publicly; repeat -> 409 (still 17)
    r_iq_ok = client.post(
        f"/api/admin/interview-submissions/{iq1['question']['id']}/review",
        headers=admin_headers,
        json={"decision": "approve", "admin_reply": "内容真实详实，感谢分享！"},
    )
    assert r_iq_ok.status_code == 200
    assert r_iq_ok.json()["status"] == "published"
    assert r_iq_ok.json()["rewarded_credits"] == 2
    assert r_iq_ok.json()["submitter_credits"] == 17

    r_iq_dup = client.post(
        f"/api/admin/interview-submissions/{iq1['question']['id']}/review",
        headers=admin_headers,
        json={"decision": "approve"},
    )
    assert r_iq_dup.status_code == 409
    assert client.get("/api/profile", headers=user_headers).json()["credits"] == 17

    # Track B: Reject iq2 -> 0 credits (still 17), stays hidden publicly
    r_iq_rej = client.post(
        f"/api/admin/interview-submissions/{iq2['question']['id']}/review",
        headers=admin_headers,
        json={"decision": "reject", "admin_reply": "与已有题目重复度较高"},
    )
    assert r_iq_rej.status_code == 200
    assert r_iq_rej.json()["status"] == "rejected"
    assert r_iq_rej.json()["rewarded_credits"] == 0
    assert r_iq_rej.json()["submitter_credits"] == 17

    # Public company detail shows ONLY iq1 (published)
    detail = client.get("/api/companies/detail", params={"name": "未来科技"}).json()
    assert detail["interview_question_count"] == 1
    assert detail["interview_questions"][0]["id"] == iq1["question"]["id"]

    # Pending summary drops to 0
    summary_after = client.get("/api/admin/pending-summary", headers=admin_headers).json()
    assert summary_after["total_pending"] == 0
