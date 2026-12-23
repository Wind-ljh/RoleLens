"""Offline tests for admin-only operational analytics dashboard & silent pageview beacons."""

from __future__ import annotations

import io
import uuid
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.recommendations import get_reranker_provider
from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.auth import (
    ASIA_SHANGHAI_TZ,
    create_access_token,
    hash_password,
    shanghai_today,
)
from backend.app.core.config import get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.analytics import AIUsageEvent, PageViewEvent
from backend.app.models.job import Job, JobSource, JobSourceLink
from backend.app.models.user import User, UserProfile
from backend.app.services.analytics_service import (
    PageViewDeduplicator,
    get_pageview_deduplicator,
)
from backend.app.services.auth_security import normalize_email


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


def _create_user_with_token(
    s: Session, *, email: str, role: str, created_at: datetime | None = None
) -> tuple[User, UserProfile, str]:
    settings = get_settings()
    u = User(
        id=uuid.uuid4(),
        email=email,
        canonical_email=normalize_email(email),
        email_verified=True,
        password_hash=hash_password("Pass123456"),
        nickname=email.split("@")[0],
        role=role,
        created_at=created_at or datetime.now(timezone.utc),
    )
    p = UserProfile(
        id=uuid.uuid4(),
        user_id=u.id,
        email=email,
        username=u.nickname,
        onboarding_completed=True,
        credits=10,
    )
    s.add_all([u, p])
    s.flush()
    tok, _ = create_access_token(u.id, u.email, settings)
    return u, p, tok


@pytest.fixture()
def analytics_env() -> Generator[dict[str, Any], None, None]:
    get_pageview_deduplicator().clear()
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

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_resume_embedding_provider] = lambda: None
    app.dependency_overrides[get_reranker_provider] = lambda: None

    with SessionLocal() as s:
        admin_u, admin_p, admin_tok = _create_user_with_token(
            s, email="ops-admin@swu.edu.cn", role="admin"
        )
        normal_u, normal_p, normal_tok = _create_user_with_token(
            s, email="student@swu.edu.cn", role="user"
        )
        s.commit()

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "SessionLocal": SessionLocal,
                "admin_id": admin_u.id,
                "admin_profile_id": admin_p.id,
                "admin_headers": {"Authorization": f"Bearer {admin_tok}"},
                "user_id": normal_u.id,
                "user_profile_id": normal_p.id,
                "user_headers": {"Authorization": f"Bearer {normal_tok}"},
            }
    finally:
        app.dependency_overrides.clear()
        get_pageview_deduplicator().clear()
        engine.dispose()


def test_admin_analytics_rbac_guards(analytics_env: dict[str, Any]) -> None:
    client: TestClient = analytics_env["client"]
    assert client.get("/api/admin/analytics/overview").status_code == 401
    assert (
        client.get(
            "/api/admin/analytics/overview",
            headers=analytics_env["user_headers"],
        ).status_code
        == 403
    )
    ok = client.get(
        "/api/admin/analytics/overview?days=14",
        headers=analytics_env["admin_headers"],
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["days"] == 14
    assert body["timezone"] == "Asia/Shanghai"
    assert len(body["daily_traffic"]) == 14
    assert len(body["daily_growth_and_ai"]) == 14
    assert all(pt["pv"] == 0 and pt["uv"] == 0 for pt in body["daily_traffic"])
    assert body["kpis"]["total_users"] == 2
    assert body["kpis"]["active_jobs_count"] == 0


def test_pageview_pv_uv_debounce_bot_and_admin_filters(
    analytics_env: dict[str, Any],
) -> None:
    client: TestClient = analytics_env["client"]
    dedup = get_pageview_deduplicator()

    # 1. Admin paths & bots must be ignored
    r_admin = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "vis-aaa", "path": "/admin/dashboard"},
    )
    assert r_admin.status_code == 200
    assert r_admin.json() == {"accepted": False, "reason": "path_ignored"}

    r_admin_root = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "vis-aaa", "path": "/admin"},
    )
    assert r_admin_root.json() == {"accepted": False, "reason": "path_ignored"}

    for bot_ua in ("Googlebot/2.1 (+http://www.google.com/bot.html)", "HeadlessChrome/120.0"):
        r_bot = client.post(
            "/api/analytics/pageview",
            json={"visitor_id": "vis-bot", "path": "/jobs"},
            headers={"User-Agent": bot_ua},
        )
        assert r_bot.status_code == 200
        assert r_bot.json() == {"accepted": False, "reason": "bot_filtered"}

    # 2. First view accepted; immediate duplicate within 5s debounced
    r1 = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "vis-111", "path": "/jobs?tab=all"},
        headers=analytics_env["user_headers"],
    )
    assert r1.json() == {"accepted": True, "reason": None}

    r_dup = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "vis-111", "path": "/jobs"},
    )
    assert r_dup.json() == {"accepted": False, "reason": "debounced"}

    # 3. Same visitor after debounce window -> PV increments, UV stays 1
    dedup.clear()
    r2 = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "vis-111", "path": "/jobs"},
    )
    assert r2.json() == {"accepted": True, "reason": None}

    # 4. Different visitor -> both PV and UV increment
    r3 = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "vis-222", "path": "/interviews"},
    )
    assert r3.json() == {"accepted": True, "reason": None}

    ov = client.get(
        "/api/admin/analytics/overview?days=7",
        headers=analytics_env["admin_headers"],
    ).json()
    assert ov["kpis"]["today_pv"] == 3
    assert ov["kpis"]["today_uv"] == 2
    assert ov["top_pages"][0] == {"path": "/jobs", "pv": 2, "uv": 1}
    assert ov["top_pages"][1] == {"path": "/interviews", "pv": 1, "uv": 1}

    # Clock-injection check on debounce TTL behavior
    now_t = [100.0]
    local_dedup = PageViewDeduplicator(ttl_seconds=5.0, clock=lambda: now_t[0])
    assert local_dedup.allow("u1", "/a") is True
    now_t[0] = 104.9
    assert local_dedup.allow("u1", "/a") is False
    now_t[0] = 105.0
    assert local_dedup.allow("u1", "/a") is True


def test_zero_fill_utc8_aggregation_and_resume_hook(
    analytics_env: dict[str, Any],
) -> None:
    client: TestClient = analytics_env["client"]
    SessionLocal = analytics_env["SessionLocal"]
    today_sh = shanghai_today()
    two_days_ago = today_sh - timedelta(days=2)
    yesterday = today_sh - timedelta(days=1)

    with SessionLocal() as s:
        # User registered 2 days ago in UTC+8 (00:30 CST -> 16:30 UTC previous day)
        cst_dt = datetime(
            two_days_ago.year,
            two_days_ago.month,
            two_days_ago.day,
            0,
            30,
            tzinfo=ASIA_SHANGHAI_TZ,
        ).astimezone(timezone.utc)
        _create_user_with_token(
            s, email="early@swu.edu.cn", role="user", created_at=cst_dt
        )

        # Page views on 2 days ago and yesterday (today has 0 -> zero-filled)
        s.add_all(
            [
                PageViewEvent(
                    event_date=two_days_ago,
                    visitor_id="v-hist-1",
                    user_id=analytics_env["user_id"],
                    path="/",
                ),
                PageViewEvent(
                    event_date=yesterday,
                    visitor_id="v-hist-2",
                    user_id=None,
                    path="/jobs",
                ),
                PageViewEvent(
                    event_date=yesterday,
                    visitor_id="v-hist-2",
                    user_id=None,
                    path="/jobs",
                ),
            ]
        )

        # AI usage events across features
        s.add_all(
            [
                AIUsageEvent(
                    event_date=yesterday,
                    user_id=analytics_env["user_id"],
                    feature="copilot_chat",
                    action_detail="general_qa",
                    status="success",
                    latency_ms=800,
                ),
                AIUsageEvent(
                    event_date=yesterday,
                    user_id=analytics_env["user_id"],
                    feature="mock_interview",
                    action_detail="mock_interview",
                    status="error",
                    latency_ms=1200,
                ),
                AIUsageEvent(
                    event_date=today_sh,
                    user_id=analytics_env["user_id"],
                    feature="job_match",
                    action_detail="recommendations",
                    status="success",
                    latency_ms=300,
                ),
            ]
        )

        # Job pool with M:N duplicate link to verify DISTINCT counting
        job1 = Job(
            title="Python 后端实习生",
            company_name="测试科技",
            category="tech_rd",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="Python FastAPI",
            is_active=True,
        )
        src1 = JobSource(
            source_platform="ncss_national",
            source_channel="intern",
            external_job_id="n-1",
            url="https://example.com/1",
            url_hash="u-1",
            raw_title="Python 后端实习生",
            raw_content="Python FastAPI",
            content_hash="c-1",
        )
        src2 = JobSource(
            source_platform="meituan_campus",
            source_channel="intern",
            external_job_id="m-1",
            url="https://example.com/2",
            url_hash="u-2",
            raw_title="Python 后端实习生",
            raw_content="Python FastAPI",
            content_hash="c-2",
        )
        s.add_all([job1, src1, src2])
        s.flush()
        s.add_all(
            [
                JobSourceLink(job_id=job1.id, source_id=src1.id, is_primary=True),
                JobSourceLink(job_id=job1.id, source_id=src2.id, is_primary=False),
            ]
        )
        s.commit()

    # Upload real DOCX resume -> must auto-write `resume_parse` success event without breaking upload
    docx_bytes = _build_docx_bytes("Python FastAPI PostgreSQL")
    up = client.post(
        "/api/resumes/upload",
        files={
            "file": (
                "cv.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=analytics_env["user_headers"],
    )
    assert up.status_code == 200

    with SessionLocal() as s:
        resume_events = (
            s.execute(
                select(AIUsageEvent).where(AIUsageEvent.feature == "resume_parse")
            )
            .scalars()
            .all()
        )
        assert len(resume_events) == 1
        assert resume_events[0].status == "success"
        assert resume_events[0].action_detail == "upload"

    ov = client.get(
        "/api/admin/analytics/overview?days=7",
        headers=analytics_env["admin_headers"],
    ).json()

    assert len(ov["daily_traffic"]) == 7
    assert len(ov["daily_growth_and_ai"]) == 7

    traffic_by_date = {pt["date"]: pt for pt in ov["daily_traffic"]}
    assert traffic_by_date[two_days_ago.isoformat()] == {
        "date": two_days_ago.isoformat(),
        "pv": 1,
        "uv": 1,
    }
    assert traffic_by_date[yesterday.isoformat()] == {
        "date": yesterday.isoformat(),
        "pv": 2,
        "uv": 1,
    }
    # Today has zero pageviews -> zero-filled
    assert traffic_by_date[today_sh.isoformat()]["pv"] == 0
    assert traffic_by_date[today_sh.isoformat()]["uv"] == 0
    # 4 days ago has zero -> zero-filled
    four_days_ago = (today_sh - timedelta(days=4)).isoformat()
    assert traffic_by_date[four_days_ago] == {"date": four_days_ago, "pv": 0, "uv": 0}

    growth_by_date = {pt["date"]: pt for pt in ov["daily_growth_and_ai"]}
    assert growth_by_date[two_days_ago.isoformat()]["new_users"] == 1
    assert growth_by_date[yesterday.isoformat()]["ai_calls"] == 2
    assert growth_by_date[yesterday.isoformat()]["ai_breakdown"] == {
        "resume_parse": 0,
        "job_match": 0,
        "copilot_chat": 1,
        "mock_interview": 1,
    }
    assert growth_by_date[today_sh.isoformat()]["ai_calls"] == 2
    assert growth_by_date[today_sh.isoformat()]["ai_breakdown"]["resume_parse"] == 1
    assert growth_by_date[today_sh.isoformat()]["ai_breakdown"]["job_match"] == 1

    assert ov["kpis"]["today_ai_calls"] == 2
    assert ov["kpis"]["ai_calls_7d"] == 4
    assert ov["kpis"]["total_users"] == 3
    assert ov["kpis"]["today_new_users"] == 2
    assert ov["kpis"]["active_jobs_count"] == 1  # DISTINCT even with 2 source links!
    assert ov["kpis"]["enabled_sources_count"] == 2

    feat_map = {f["feature"]: f for f in ov["ai_feature_totals"]}
    assert feat_map["copilot_chat"]["success_rate"] == 100.0
    assert feat_map["mock_interview"]["success_rate"] == 0.0
    assert feat_map["resume_parse"]["total_calls"] == 1
    assert feat_map["job_match"]["avg_latency_ms"] == 300


def test_dynamic_path_normalization_ingest_and_legacy_rows(
    analytics_env: dict[str, Any],
) -> None:
    client: TestClient = analytics_env["client"]
    SessionLocal = analytics_env["SessionLocal"]
    dedup = get_pageview_deduplicator()
    today_sh = shanghai_today()

    # Legacy un-normalized detail paths inserted directly into DB
    with SessionLocal() as s:
        s.add_all(
            [
                PageViewEvent(
                    event_date=today_sh,
                    visitor_id="v-leg-1",
                    user_id=None,
                    path="/jobs/123?from=home",
                ),
                PageViewEvent(
                    event_date=today_sh,
                    visitor_id="v-leg-2",
                    user_id=None,
                    path="/jobs/550e8400-e29b-41d4-a716-446655440000/",
                ),
                PageViewEvent(
                    event_date=today_sh,
                    visitor_id="v-leg-1",
                    user_id=None,
                    path="/interviews/45/",
                ),
                PageViewEvent(
                    event_date=today_sh,
                    visitor_id="v-leg-2",
                    user_id=None,
                    path="/companies/meituan?tab=qa",
                ),
            ]
        )
        s.commit()

    # New ingested detail paths must be collapsed immediately upon storage
    dedup.clear()
    r1 = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "v-new-1", "path": "/jobs/999?ref=list"},
    )
    assert r1.json() == {"accepted": True, "reason": None}
    r2 = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "v-new-2", "path": "/interviews/888"},
    )
    assert r2.json() == {"accepted": True, "reason": None}
    r3 = client.post(
        "/api/analytics/pageview",
        json={"visitor_id": "v-new-3", "path": "/jobs/"},
    )
    assert r3.json() == {"accepted": True, "reason": None}

    with SessionLocal() as s:
        stored_paths = {
            ev.path
            for ev in s.execute(
                select(PageViewEvent).where(PageViewEvent.visitor_id.like("v-new-%"))
            )
            .scalars()
            .all()
        }
    assert stored_paths == {"/jobs/:id", "/interviews/:id", "/jobs"}

    ov = client.get(
        "/api/admin/analytics/overview?days=7",
        headers=analytics_env["admin_headers"],
    ).json()
    top_map = {item["path"]: item for item in ov["top_pages"]}
    assert top_map["/jobs/:id"] == {"path": "/jobs/:id", "pv": 3, "uv": 3}
    assert top_map["/interviews/:id"] == {"path": "/interviews/:id", "pv": 2, "uv": 2}
    assert top_map["/companies/:name"] == {"path": "/companies/:name", "pv": 1, "uv": 1}
    assert top_map["/jobs"] == {"path": "/jobs", "pv": 1, "uv": 1}
