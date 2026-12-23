"""Comprehensive offline unit tests for Phase 4C modules.

Covers:
1. Outbound PII sanitizer (name, phone, email, 18-digit ID, WeChat/QQ, address -> [REDACTED],
   preserving C++/LangGraph/BGE-M3 and zero PII in logs).
2. Reranker graceful degradation (ReadTimeout & HTTP 429 -> 200 OK, reranker_fallback=True,
   RRF fallback ranking, recommendation_impressions persisted).
3. 3-state hard qualification gating & S_base formula precision:
   `0.45*S_sem + 0.35*S_skill + 0.20*S_pref`, verified fail -> gated_out_items,
   needs_review -> unknown in primary_items.
4. Dual-sided match evidence endpoint `[start_offset, end_offset)` slicing accuracy.
5. Anti-M:N inflation in `/api/meta/waterline` (`COUNT(DISTINCT jobs.id)`).
6. Commercialization `QuotaChecker` (`429` on exhausted daily calls / 0 credits,
   Asia/Shanghai calendar-day auto-reset) + Resume CRUD + Favorites `saved_version_id`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Generator, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import fitz
import httpx
import pytest
from docx import Document
from fastapi import Depends
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.recommendations import get_reranker_provider, list_favorites
from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.auth import (
    QuotaChecker,
    refresh_daily_quota_if_needed,
    shanghai_today,
)
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.community import CompanyInterviewQuestion
from backend.app.models.job import (
    Job,
    JobEmbedding,
    JobSource,
    JobSourceLink,
    JobVersion,
    SourceCheckpoint,
)
from backend.app.models.recommendation import RecommendationImpression, UserFeedback
from backend.app.models.resume import Resume
from backend.app.models.skill import JobSkill, Skill
from backend.app.models.user import UserProfile
from backend.app.services.company_service import get_interview_hub_overview
from backend.app.services.pii_sanitizer import (
    REDACTED,
    build_outbound_resume_text,
    sanitize_pii_text,
)
from backend.app.services.reranker import RerankScore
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
        self.query_count = 0

    def add(self, instance: object) -> None:
        self._sync.add(instance)

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        self.query_count += 1
        return self._sync.execute(statement, *args, **kwargs)

    async def get(self, entity: Any, ident: Any) -> Any:
        return self._sync.get(entity, ident)

    async def flush(self) -> None:
        self._sync.flush()

    async def commit(self) -> None:
        self._sync.commit()

    async def rollback(self) -> None:
        self._sync.rollback()


def _unit_vec(idx: int) -> list[float]:
    v = [0.0] * 1024
    v[idx % 1024] = 1.0
    return v


class _MockEmbeddingProvider:
    model = "BAAI/bge-m3"

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            if "python" in t.lower() or "langgraph" in t.lower():
                out.append(_unit_vec(0))
            else:
                out.append(_unit_vec(1))
        return out


class _OkRerankerProvider:
    async def rerank(
        self, query: str, documents: Sequence[str], *, top_n: int | None = None
    ) -> list[RerankScore]:
        del query, top_n
        return [
            RerankScore(
                index=idx,
                relevance_score=(0.95 if "Python" in doc else 0.45),
            )
            for idx, doc in enumerate(documents)
        ]


class _TimeoutRerankerProvider:
    async def rerank(
        self, query: str, documents: Sequence[str], *, top_n: int | None = None
    ) -> list[RerankScore]:
        del query, documents, top_n
        raise httpx.ReadTimeout("Simulated Reranker timeout")


class _RateLimit429RerankerProvider:
    async def rerank(
        self, query: str, documents: Sequence[str], *, top_n: int | None = None
    ) -> list[RerankScore]:
        del query, documents, top_n
        req = httpx.Request("POST", "https://api.siliconflow.cn/v1/rerank")
        resp = httpx.Response(429, request=req, text="Too Many Requests")
        raise httpx.HTTPStatusError("429", request=req, response=resp)


@pytest.fixture()
def phase4c_env() -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    bm25_mgr = BM25IndexManager()
    emb_provider = _MockEmbeddingProvider()
    ok_reranker = _OkRerankerProvider()

    # Mount a temporary AI quota-guarded test route on app for QuotaChecker verification
    quota_test_route_path = "/api/_test/quota-probe"
    if not any(getattr(r, "path", None) == quota_test_route_path for r in app.routes):
        @app.get(quota_test_route_path)
        async def _quota_probe_route(
            user: UserProfile = Depends(QuotaChecker(cost_credits=1, count_daily_llm=True)),
        ) -> dict[str, Any]:
            return {
                "ok": True,
                "credits": user.credits,
                "daily_llm_calls": user.daily_llm_calls,
            }

    async def _override_db():
        with SessionLocal() as sync_s:
            yield _AsyncSqliteAdapter(sync_s)

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_bm25_manager] = lambda: bm25_mgr
    app.dependency_overrides[get_resume_embedding_provider] = lambda: emb_provider
    app.dependency_overrides[get_reranker_provider] = lambda: ok_reranker

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "SessionLocal": SessionLocal,
                "bm25_manager": bm25_mgr,
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_outbound_pii_sanitizer_scrubs_all_pii_and_keeps_tech_stack() -> None:
    raw_resume = (
        "姓名：张小凡 | 138-0013-8888 | zhangxiaofan@swu.edu.cn\n"
        "身份证号：50010920040512123X\n"
        "微信号：wx_zxf2027 QQ: 889911223\n"
        "家庭住址：重庆市北碚区天生路2号西南大学橘园11栋402室\n"
        "教育背景\n"
        "西南大学 计算机科学与技术 本科 2027届\n"
        "专业技能\n"
        "精通 Python、C++、.NET、Node.js、BGE-M3 与 LangGraph 智能体编排\n"
        "项目经历\n"
        "JobPilot 高校就业系统：负责 bm25s + pgvector 混合检索优化"
    )
    scrubbed = sanitize_pii_text(raw_resume)
    for sensitive in (
        "张小凡",
        "138-0013-8888",
        "zhangxiaofan@swu.edu.cn",
        "50010920040512123X",
        "wx_zxf2027",
        "889911223",
        "橘园11栋402室",
    ):
        assert sensitive not in scrubbed
    assert REDACTED in scrubbed

    chunks = [
        {"chunk_id": "r1", "section": "summary", "text": "姓名：张小凡 | 13800138888"},
        {"chunk_id": "r2", "section": "skills", "text": "精通 C++、Node.js、BGE-M3、LangGraph"},
        {"chunk_id": "r3", "section": "projects", "text": "实现 JobPilot 混合检索系统，联系邮箱 test@swu.edu.cn"},
    ]
    outbound = build_outbound_resume_text(chunks)
    assert "张小凡" not in outbound
    assert "13800138888" not in outbound
    assert "test@swu.edu.cn" not in outbound
    for tech in ("C++", "Node.js", "BGE-M3", "LangGraph"):
        assert tech in outbound


def _seed_recommendation_fixture(SessionLocal: Any) -> dict[str, Any]:
    with SessionLocal() as s:
        user = UserProfile(
            username="student_4c",
            email="student_4c@swu.edu.cn",
            education_level="本科",
            graduation_cohort="2027届",
            target_cities=["重庆"],
            target_categories=["ai_algorithm"],
            available_months=4,
            expected_salary_min=10000,
            plan_tier="free",
            credits=10,
            daily_llm_calls=0,
            daily_quota_reset_date=shanghai_today(),
        )
        s.add(user)
        s.flush()

        sk_py = Skill(canonical_name="Python", domain="cs", aliases=["python"])
        sk_lg = Skill(canonical_name="LangGraph", domain="ai", aliases=["langgraph"])
        s.add_all([sk_py, sk_lg])
        s.flush()

        resume = Resume(
            user_id=user.id,
            file_name="clean_cv.pdf",
            file_type="pdf",
            file_hash="hash_cv_001",
            major="计算机科学与技术",
            graduation_cohort="2027届",
            resume_chunks=[
                {"chunk_id": "r1", "section": "education", "text": "西南大学 本科 2027届"},
                {"chunk_id": "r2", "section": "skills", "text": "精通 Python 与 LangGraph"},
                {"chunk_id": "r3", "section": "projects", "text": "开发智能推荐系统"},
            ],
            parsed_profile={"extracted_skills": ["Python", "LangGraph"]},
        )
        s.add(resume)
        s.flush()

        # Job 1: High match + verified本科要求 -> primary_items (gate_status="pass")
        c1_text = "面向2027届本科及以上学历毕业生，精通 Python 与 LangGraph。"
        job_pass = Job(
            title="AI 应用开发工程师",
            company_name="星辰智能",
            city="重庆",
            category="ai_algorithm",
            source_type="single_job",
            extraction_status="extracted",
            degree_requirement="本科及以上",
            graduation_cohort="2027届",
            salary_raw="12K-18K",
            salary_min=12000,
            salary_max=18000,
            description_clean=c1_text,
            description_chunks=[{"chunk_id": "c1", "text": c1_text}],
            extracted_payload={
                "hard_requirements": {
                    "degree": {
                        "raw_value": "本科及以上",
                        "effective_value": "本科及以上",
                        "source_chunk_id": "c1",
                        "quote": "本科及以上学历",
                        "evidence": {
                            "status": "verified",
                            "method": "exact_match",
                            "tier": 1,
                            "chunk_id": "c1",
                            "start_offset": 10,
                            "end_offset": 17,
                        },
                    },
                    "graduation_cohort": {
                        "raw_value": "2027届",
                        "effective_value": "2027届",
                        "source_chunk_id": "c1",
                        "quote": "2027届",
                        "evidence": {
                            "status": "verified",
                            "method": "exact_match",
                            "tier": 1,
                            "chunk_id": "c1",
                            "start_offset": 5,
                            "end_offset": 10,
                        },
                    },
                }
            },
            published_at=datetime.now(timezone.utc),
        )

        # Job 2: Verified 硕士及以上 -> user is 本科 -> gated_out_items (gate_status="fail")
        c2_text = "硬性要求：硕士及以上学历，熟悉 Python。"
        job_fail = Job(
            title="大模型算法研究员",
            company_name="深空实验室",
            city="重庆",
            category="ai_algorithm",
            source_type="single_job",
            extraction_status="extracted",
            degree_requirement="硕士及以上",
            salary_min=20000,
            salary_max=30000,
            description_clean=c2_text,
            description_chunks=[{"chunk_id": "c1", "text": c2_text}],
            extracted_payload={
                "hard_requirements": {
                    "degree": {
                        "raw_value": "硕士及以上",
                        "effective_value": "硕士及以上",
                        "source_chunk_id": "c1",
                        "quote": "硕士及以上学历",
                        "evidence": {
                            "status": "verified",
                            "method": "exact_match",
                            "tier": 1,
                            "chunk_id": "c1",
                            "start_offset": 5,
                            "end_offset": 12,
                        },
                    }
                }
            },
            published_at=datetime.now(timezone.utc),
        )

        # Job 3: needs_review 硕士及以上 -> MUST downgrade to `unknown` & remain in primary_items
        c3_text = "优先考虑研究生及以上，熟练使用 Python。"
        job_unknown = Job(
            title="数据智能工程师",
            company_name="云端数据",
            city="重庆",
            category="ai_algorithm",
            source_type="single_job",
            extraction_status="extracted",
            degree_requirement="硕士及以上",
            salary_min=11000,
            salary_max=15000,
            description_clean=c3_text,
            description_chunks=[{"chunk_id": "c1", "text": c3_text}],
            extracted_payload={
                "hard_requirements": {
                    "degree": {
                        "raw_value": "硕士及以上",
                        "effective_value": None,
                        "source_chunk_id": "c1",
                        "quote": "硕士及以上",
                        "evidence": {
                            "status": "needs_review",
                            "method": "fuzzy_span_alignment",
                            "tier": 3,
                            "chunk_id": "c1",
                            "start_offset": 4,
                            "end_offset": 10,
                        },
                    }
                }
            },
            published_at=datetime.now(timezone.utc),
        )

        s.add_all([job_pass, job_fail, job_unknown])
        s.flush()

        # Add skills with exact offsets on job_pass
        py_start = c1_text.index("Python")
        lg_start = c1_text.index("LangGraph")
        s.add_all(
            [
                JobSkill(
                    job_id=job_pass.id,
                    skill_id=sk_py.id,
                    raw_skill_name="Python",
                    requirement_type="mandatory",
                    is_required=True,
                    evidence_quote="Python",
                    chunk_id="c1",
                    start_offset=py_start,
                    end_offset=py_start + len("Python"),
                    verification_status="verified",
                    verification_tier=1,
                ),
                JobSkill(
                    job_id=job_pass.id,
                    skill_id=sk_lg.id,
                    raw_skill_name="LangGraph",
                    requirement_type="preferred",
                    is_required=False,
                    evidence_quote="LangGraph",
                    chunk_id="c1",
                    start_offset=lg_start,
                    end_offset=lg_start + len("LangGraph"),
                    verification_status="verified",
                    verification_tier=1,
                ),
                JobSkill(
                    job_id=job_fail.id,
                    skill_id=sk_py.id,
                    raw_skill_name="Python",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                    verification_tier=1,
                ),
                JobSkill(
                    job_id=job_unknown.id,
                    skill_id=sk_py.id,
                    raw_skill_name="Python",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                    verification_tier=1,
                ),
            ]
        )

        for j in (job_pass, job_fail, job_unknown):
            s.add(
                JobEmbedding(
                    job_id=j.id,
                    embedding_type="full",
                    chunk_id="full",
                    chunk_text=j.description_clean,
                    model_name="BAAI/bge-m3",
                    embedding=_unit_vec(0),
                )
            )

        src = JobSource(
            source_platform="swu_cqbys",
            source_channel="swu_campus",
            external_job_id="741999",
            url="https://swu.cqbys.com/campus/view/id/741999",
            url_hash="urlhash_741999",
            raw_title=job_pass.title,
            raw_content=c1_text,
            content_hash="chash_741999",
        )
        s.add(src)
        s.flush()
        s.add(JobSourceLink(job_id=job_pass.id, source_id=src.id, is_primary=True))
        s.add(
            JobVersion(
                source_id=src.id,
                version_no=1,
                content_hash="chash_741999",
                raw_title=job_pass.title,
                raw_content=c1_text,
            )
        )
        s.commit()

        return {
            "user_id": str(user.id),
            "resume_id": str(resume.id),
            "job_pass_id": str(job_pass.id),
            "job_fail_id": str(job_fail.id),
            "job_unknown_id": str(job_unknown.id),
            "source_id": str(src.id),
        }


def test_pdf_upload_rejects_bad_header_then_parses_valid_file(phase4c_env: dict[str, Any]) -> None:
    client = phase4c_env["client"]
    path = "/api/resumes/upload"
    invalid = client.post(path, files={"file": ("cv.pdf", b"invalid", "application/pdf")})
    assert invalid.status_code == 400
    assert "Invalid PDF header" in invalid.json()["detail"]

    with fitz.open() as doc:
        doc.new_page().insert_text((50, 60), "Skills\nPython, SQL, FastAPI")
        pdf = doc.tobytes()
    uploaded = client.post(path, files={"file": ("cv.pdf", pdf, "application/pdf")})
    assert uploaded.status_code == 200
    assert any("Python" in c["text"] for c in uploaded.json()["resume_chunks"])


@pytest.mark.asyncio
async def test_interview_overview_batches_active_jobs(phase4c_env: dict[str, Any]) -> None:
    ids = _seed_recommendation_fixture(phase4c_env["SessionLocal"])
    with phase4c_env["SessionLocal"]() as session:
        db = _AsyncSqliteAdapter(session)
        empty = await get_interview_hub_overview(db)
        assert empty.company_count == empty.question_count == empty.recent_30d_count == 0
        assert empty.companies == []

        now = datetime.now(timezone.utc)
        for name, status, days in [
            ("星辰智能", "approved", 1), (" 星辰智能 ", "published", 35),
            ("深空实验室", "published", 2), ("无在招岗位", "approved", 3),
            ("未审核", "pending", 0), ("未通过", "rejected", 0),
        ]:
            session.add(CompanyInterviewQuestion(
                user_id=uuid.UUID(ids["user_id"]), company_name=name,
                normalized_company_name=name.strip(), job_title="工程师",
                interview_round="first", question_type="algorithm",
                question_text="面试题", question_hash=uuid.uuid4().hex,
                status=status, created_at=now - timedelta(days=days),
            ))
        session.get(Job, uuid.UUID(ids["job_fail_id"])).is_active = False
        session.flush()
        db.query_count = 0
        overview = await get_interview_hub_overview(db)
        assert db.query_count <= 3
        assert (overview.company_count, overview.question_count, overview.recent_30d_count) == (3, 4, 3)
        assert [c.active_job_count for c in overview.companies] == [1, 0, 0]
        assert overview.companies[0].question_count == 2
        assert len(overview.latest_shares) == 4


@pytest.mark.asyncio
async def test_favorites_batch_versions_and_keep_latest_save(phase4c_env: dict[str, Any]) -> None:
    ids = _seed_recommendation_fixture(phase4c_env["SessionLocal"])
    with phase4c_env["SessionLocal"]() as session:
        user = session.get(UserProfile, uuid.UUID(ids["user_id"]))
        now = datetime.now(timezone.utc)
        for days, key in enumerate(["job_pass_id", "job_fail_id", "job_pass_id"]):
            session.add(UserFeedback(
                user_id=user.id, job_id=uuid.UUID(ids[key]), action="saved",
                created_at=now - timedelta(days=days),
            ))
        session.flush()
        db = _AsyncSqliteAdapter(session)
        favorites = await list_favorites(user=user, db=db)
        assert db.query_count == 1
        assert favorites.total == 2
        first, second = favorites.items
        assert first.saved_at.replace(tzinfo=timezone.utc) == now
        assert first.latest_version_id is not None and not first.version_changed
        assert second.latest_version_id is None and not second.version_changed


def test_recommendations_three_state_gates_formula_and_evidence(
    phase4c_env: dict[str, Any],
) -> None:
    client: TestClient = phase4c_env["client"]
    SessionLocal = phase4c_env["SessionLocal"]
    ids = _seed_recommendation_fixture(SessionLocal)

    headers = {"X-User-Id": ids["user_id"]}
    resp = client.post(
        "/api/recommendations",
        json={"resume_id": ids["resume_id"], "top_k": 10},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["reranker_used"] is True
    assert data["reranker_fallback"] is False

    primary_ids = [it["job_id"] for it in data["primary_items"]]
    gated_ids = [it["job_id"] for it in data["gated_out_items"]]

    # Verified fail -> gated_out_items; needs_review -> unknown in primary_items
    assert ids["job_fail_id"] in gated_ids
    assert ids["job_pass_id"] in primary_ids
    assert ids["job_unknown_id"] in primary_ids

    unknown_item = next(
        it for it in data["primary_items"] if it["job_id"] == ids["job_unknown_id"]
    )
    assert unknown_item["gate_status"] == "unknown"
    assert len(unknown_item["unknown_reasons"]) >= 1

    # Formula precision check: S_base = 0.45*S_sem + 0.35*S_skill + 0.20*S_pref
    for item in data["primary_items"] + data["gated_out_items"]:
        sb = item["score_breakdown"]
        for val in (sb["match_score"], sb["s_semantic"], sb["s_skill"], sb["s_preference"]):
            assert 0.0 <= val <= 1.0
        expected = round(
            0.45 * sb["s_semantic"] + 0.35 * sb["s_skill"] + 0.20 * sb["s_preference"],
            4,
        )
        assert sb["match_score"] == pytest.approx(expected, abs=1e-4)

    # Dual-sided match evidence endpoint check
    ev_resp = client.get(
        f"/api/recommendations/{ids['job_pass_id']}/evidence",
        params={"resume_id": ids["resume_id"]},
        headers=headers,
    )
    assert ev_resp.status_code == 200, ev_resp.text
    ev_data = ev_resp.json()
    assert len(ev_data["jd_chunks"]) == 1
    jd_chunk = ev_data["jd_chunks"][0]
    assert len(jd_chunk["highlights"]) >= 3
    for hl in jd_chunk["highlights"]:
        sliced = jd_chunk["text"][hl["start_offset"] : hl["end_offset"]]
        assert len(sliced) > 0
        if hl["label"] in ("Python", "LangGraph"):
            assert sliced == hl["label"]
    assert any("Python" in rc["matched_terms"] for rc in ev_data["resume_chunks"])


def test_reranker_graceful_fallback_on_timeout_and_429(
    phase4c_env: dict[str, Any],
) -> None:
    client: TestClient = phase4c_env["client"]
    SessionLocal = phase4c_env["SessionLocal"]
    ids = _seed_recommendation_fixture(SessionLocal)
    headers = {"X-User-Id": ids["user_id"]}

    # 1. Timeout -> 200 OK + reranker_fallback=True
    app.dependency_overrides[get_reranker_provider] = lambda: _TimeoutRerankerProvider()
    r_timeout = client.post(
        "/api/recommendations",
        json={"resume_id": ids["resume_id"], "top_k": 10},
        headers=headers,
    )
    assert r_timeout.status_code == 200
    b1 = r_timeout.json()
    assert b1["reranker_used"] is False
    assert b1["reranker_fallback"] is True
    assert b1["fallback_notice"] is not None
    assert len(b1["primary_items"]) >= 1

    # 2. HTTP 429 -> 200 OK + reranker_fallback=True
    app.dependency_overrides[get_reranker_provider] = lambda: _RateLimit429RerankerProvider()
    r_429 = client.post(
        "/api/recommendations",
        json={"resume_id": ids["resume_id"], "top_k": 10},
        headers=headers,
    )
    assert r_429.status_code == 200
    b2 = r_429.json()
    assert b2["reranker_used"] is False
    assert b2["reranker_fallback"] is True

    with SessionLocal() as s:
        impressions = s.execute(select(RecommendationImpression)).scalars().all()
        assert len(impressions) >= 6
        assert any(imp.reranker_fallback is True for imp in impressions)


def test_waterline_prevents_mn_join_count_inflation(
    phase4c_env: dict[str, Any],
) -> None:
    client: TestClient = phase4c_env["client"]
    SessionLocal = phase4c_env["SessionLocal"]

    # Construct 1 Job linked to 3 JobSources and 5 JobSkills!
    with SessionLocal() as s:
        job = Job(
            title="全栈工程实习生",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="Python FastAPI React PostgreSQL Docker",
            is_active=True,
        )
        s.add(job)
        s.flush()

        for idx in range(3):
            src = JobSource(
                source_platform="swu_cqbys",
                source_channel="swu_campus",
                external_job_id=f"ext-mn-{idx}",
                url=f"https://swu.cqbys.com/campus/view/id/{9000 + idx}",
                url_hash=f"uh-mn-{idx}",
                raw_title=job.title,
                raw_content=job.description_clean,
                content_hash=f"ch-mn-{idx}",
            )
            s.add(src)
            s.flush()
            s.add(
                JobSourceLink(
                    job_id=job.id, source_id=src.id, is_primary=(idx == 0)
                )
            )

        for sk_name in ("Python", "FastAPI", "React", "PostgreSQL", "Docker"):
            s.add(
                JobSkill(
                    job_id=job.id,
                    raw_skill_name=sk_name,
                    requirement_type="mandatory",
                    is_required=True,
                )
            )

        now_utc = datetime.now(timezone.utc)
        s.add(
            SourceCheckpoint(
                source_name="swu_cqbys",
                channel="swu_campus",
                endpoint_url="https://swu.cqbys.com/campus",
                last_run_at=now_utc,
                last_success_at=now_utc,
                last_status="ok",
            )
        )
        s.commit()

    resp = client.get("/api/meta/waterline")
    assert resp.status_code == 200
    data = resp.json()
    # STRICT ANTI-INFLATION ASSERTION: MUST be 1 (not 3 and not 15)
    assert data["total_active_jobs"] == 1
    assert len(data["sources"]) == 1
    assert data["sources"][0]["active_job_count"] == 1
    assert data["sources"][0]["last_success_at"] is not None


def test_quota_checker_429_resume_crud_and_favorites_saved_version(
    phase4c_env: dict[str, Any],
    tmp_path: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client: TestClient = phase4c_env["client"]
    SessionLocal = phase4c_env["SessionLocal"]

    # 1. QuotaChecker enforcement & Asia/Shanghai daily reset
    with SessionLocal() as s:
        u_exhaust_calls = UserProfile(
            username="quota_calls_user",
            plan_tier="free",
            credits=10,
            daily_llm_calls=20,  # equals FREE_DAILY_LLM_QUOTA=20
            daily_quota_reset_date=shanghai_today(),
        )
        u_zero_credits = UserProfile(
            username="quota_credits_user",
            plan_tier="free",
            credits=0,
            daily_llm_calls=0,
            daily_quota_reset_date=shanghai_today(),
        )
        u_yesterday = UserProfile(
            username="quota_yesterday_user",
            plan_tier="free",
            credits=5,
            daily_llm_calls=20,
            daily_quota_reset_date=shanghai_today() - timedelta(days=1),
        )
        s.add_all([u_exhaust_calls, u_zero_credits, u_yesterday])
        s.commit()
        id_calls = str(u_exhaust_calls.id)
        id_credits = str(u_zero_credits.id)
        id_yesterday = str(u_yesterday.id)

    assert client.get("/api/_test/quota-probe", headers={"X-User-Id": id_calls}).status_code == 429
    assert client.get("/api/_test/quota-probe", headers={"X-User-Id": id_credits}).status_code == 429

    # Crossed calendar day in Asia/Shanghai -> resets daily_llm_calls=0 and succeeds!
    r_reset = client.get("/api/_test/quota-probe", headers={"X-User-Id": id_yesterday})
    assert r_reset.status_code == 200
    assert r_reset.json()["daily_llm_calls"] == 1
    assert r_reset.json()["credits"] == 4

    # Profile GET & PATCH
    r_prof = client.get("/api/profile", headers={"X-User-Id": id_yesterday})
    assert r_prof.status_code == 200
    assert r_prof.json()["plan_tier"] == "free"
    r_patch_prof = client.patch(
        "/api/profile",
        json={"target_cities": ["重庆", "成都"], "available_months": 6},
        headers={"X-User-Id": id_yesterday},
    )
    assert r_patch_prof.status_code == 200
    assert r_patch_prof.json()["target_cities"] == ["重庆", "成都"]

    # 2. Resume upload (with PII scrub + log scrub) -> GET -> PATCH -> DELETE
    docx_file = tmp_path / "sample_cv.docx"
    doc = Document()
    doc.add_paragraph("姓名：李测试 | 13912345678 | secret_cv@swu.edu.cn")
    doc.add_paragraph("专业技能")
    doc.add_paragraph("精通 Python, FastAPI, C++, LangGraph")
    doc.save(str(docx_file))

    with caplog.at_level(logging.DEBUG, logger="jobpilot.resume_parser"):
        r_up = client.post(
            "/api/resumes/upload",
            files={
                "file": (
                    "sample_cv.docx",
                    docx_file.read_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            data={"major": "计算机科学", "graduation_cohort": "2027届"},
        )
    assert r_up.status_code == 200, r_up.text
    up_body = r_up.json()
    resume_id = up_body["id"]
    assert up_body["vectorized"] is True
    # PII scrubbed from stored resume chunks
    joined_chunks = "\n".join(c["text"] for c in up_body["resume_chunks"])
    assert "13912345678" not in joined_chunks
    assert "secret_cv@swu.edu.cn" not in joined_chunks
    assert "LangGraph" in joined_chunks

    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "13912345678" not in all_logs
    assert "secret_cv@swu.edu.cn" not in all_logs

    # PATCH resume
    r_patch_res = client.patch(
        f"/api/resumes/{resume_id}",
        json={"major": "人工智能"},
    )
    assert r_patch_res.status_code == 200
    assert r_patch_res.json()["major"] == "人工智能"

    # DELETE resume
    r_del_res = client.delete(f"/api/resumes/{resume_id}")
    assert r_del_res.status_code == 200
    assert r_del_res.json()["db_deleted"] is True
    assert client.get(f"/api/resumes/{resume_id}").status_code == 404

    # 3. Feedback & Favorites saved_version_id tracking
    ids = _seed_recommendation_fixture(SessionLocal)
    fb_resp = client.post(
        "/api/feedback",
        json={"job_id": ids["job_pass_id"], "action": "saved", "reason_tags": ["技术匹配"]},
        headers={"X-User-Id": ids["user_id"]},
    )
    assert fb_resp.status_code == 200
    assert fb_resp.json()["saved_version_id"] is not None
    repeated = client.post(
        "/api/feedback",
        json={"job_id": ids["job_pass_id"], "action": "saved", "reason_tags": ["技术匹配"]},
        headers={"X-User-Id": ids["user_id"]},
    )
    assert repeated.json()["id"] == fb_resp.json()["id"]

    fav_before = client.get("/api/favorites", headers={"X-User-Id": ids["user_id"]}).json()
    assert fav_before["total"] == 1
    assert fav_before["items"][0]["version_changed"] is False

    # Simulate newer job_version arriving -> version_changed flips to True
    with SessionLocal() as s:
        s.add(
            JobVersion(
                source_id=uuid.UUID(ids["source_id"]),
                version_no=2,
                content_hash="chash_v2",
                raw_title="AI 应用开发工程师（更新版）",
                raw_content="更新后的 JD 正文",
            )
        )
        s.commit()

    fav_after = client.get("/api/favorites", headers={"X-User-Id": ids["user_id"]}).json()
    assert fav_after["items"][0]["version_changed"] is True
