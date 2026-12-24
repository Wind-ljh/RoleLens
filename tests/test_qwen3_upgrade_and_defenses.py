"""Offline tests for Qwen3-8B dual-space upgrade & cost/latency defenses:
1. Two-layer caching (QueryVectorCache + RecommendationResultCache Top-50),
   pagination slicing reuse, automatic invalidation on resume edit or job corpus update.
2. Compact Reranker JD truncation (`build_compact_reranker_doc` <= 480 chars,
   retaining title/city/degree/core responsibility & requirement excerpts).
3. Dual-space vector isolation (`BAAI/bge-m3` vs `Qwen/Qwen3-Embedding-8B` never mixed).
4. Unauthenticated guest skip guard (0 Reranker & 0 Embedding calls on `GET /api/jobs`
   and unauthenticated `POST /api/recommendations`).
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Generator, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.recommendations import get_reranker_provider
from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import Job, JobEmbedding
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.user import UserProfile
from backend.app.services import recommender, reranker
from backend.app.services.rec_cache import BoundedTTLCache, clear_all_recommendation_caches
from backend.app.services.recommender import (
    _calibrate_embedding_cosine,
    compute_job_match_breakdown,
)
from backend.app.services.reranker import (
    DEFAULT_RERANKER_MAX_CHARS,
    RerankScore,
    build_compact_reranker_doc,
)
from backend.app.services.retriever import BM25IndexManager, get_bm25_manager


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "JSON"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT"


def test_pool_budget_evicts_whole_results_and_accounts_for_replacement(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("backend.app.services.rec_cache.time.monotonic", lambda: clock[0])
    cache = BoundedTTLCache(maxsize=5, ttl_seconds=10, weight=len)
    cache.set("first", [1, 2])
    cache.set("second", [3, 4, 5])
    assert cache.get("first") == [1, 2]
    cache.set("third", [6, 7])
    assert cache.get("second") is None
    cache.set("first", [1, 2, 3])
    cache.set("huge", list(range(6)))
    assert cache.get("huge") is None and cache.get("third") == [6, 7]
    clock[0] = 11.0
    assert cache.get("first") is None
    cache.set("new", [1, 2, 3])
    assert len(cache) == 2
    cache.clear()
    cache.set("full", list(range(5)))
    assert len(cache) == 1


def test_rec_result_cache_enforces_entry_single_pool_and_total_job_caps() -> None:
    from backend.app.services.rec_cache import (
        CachedRecommendationPool,
        REC_CACHE_MAX_ENTRIES,
        REC_CACHE_MAX_JOBS_PER_ENTRY,
        REC_CACHE_MAX_TOTAL_JOBS,
        get_rec_result_cache,
        recommendation_pool_weight,
    )

    default_cache = get_rec_result_cache()
    assert default_cache.maxsize == REC_CACHE_MAX_TOTAL_JOBS
    assert default_cache.max_entries == REC_CACHE_MAX_ENTRIES
    assert default_cache.max_item_weight == REC_CACHE_MAX_JOBS_PER_ENTRY

    def _make_pool(n_primary: int, n_gated: int = 0) -> CachedRecommendationPool:
        return CachedRecommendationPool(
            primary_items=list(range(n_primary)),
            gated_out_items=list(range(n_gated)),
            reranker_used=False,
            reranker_fallback=False,
            fallback_notice=None,
        )

    cache = BoundedTTLCache[CachedRecommendationPool](
        maxsize=10,
        ttl_seconds=60.0,
        weight=recommendation_pool_weight,
        max_entries=3,
        max_item_weight=6,
    )

    # 1. Query count cap (`max_entries=3`) evicts oldest query even when total weight (4) <= 10
    for idx in range(4):
        cache.set(f"q{idx}", _make_pool(1))
    assert len(cache) == 3
    assert cache.total_weight == 3
    assert cache.get("q0") is None
    assert cache.get("q1") is not None

    # 2. Single-query job cap (`max_item_weight=6 < maxsize=10`) skips oversized pool
    # without evicting existing entries, and invalidates stale value if key existed
    cache.set("oversized", _make_pool(5, 2))  # weight=7 > 6
    assert cache.get("oversized") is None
    assert len(cache) == 3
    cache.set("q1", _make_pool(4, 3))  # weight=7 > 6 -> drops stale q1 without touching q2/q3
    assert cache.get("q1") is None
    assert cache.get("q2") is not None and cache.get("q3") is not None
    assert cache.total_weight == 2

    # 3. Total job cap (`maxsize=10`) evicts LRU whole pools when cumulative jobs exceed 10
    cache.set("big_a", _make_pool(4, 2))  # weight=6 -> total=8 (q2=1, q3=1, big_a=6)
    assert cache.total_weight == 8
    cache.set("big_b", _make_pool(5))  # 8 + 5 = 13 > 10 -> evicts LRU q2(1), q3(1), big_a(6)
    assert cache.get("big_b") is not None
    assert cache.get("big_a") is None
    assert cache.total_weight == 5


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


def _unit_vec(idx: int) -> list[float]:
    v = [0.0] * 1024
    v[idx % 1024] = 1.0
    return v


class _CountingEmbedder:
    model = "Qwen/Qwen3-Embedding-8B"

    def __init__(self) -> None:
        self.query_calls = 0
        self.doc_calls = 0

    def embed_query(self, query: str) -> list[float]:
        del query
        self.query_calls += 1
        return _unit_vec(0)

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.doc_calls += len(texts)
        return [_unit_vec(0) for _ in texts]


class _CountingReranker:
    model = "Qwen/Qwen3-Reranker-8B"

    def __init__(self) -> None:
        self.calls = 0
        self.last_docs: list[str] = []

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> list[RerankScore]:
        del query, top_n
        self.calls += 1
        self.last_docs = list(documents)
        return [
            RerankScore(index=i, relevance_score=max(0.01, 0.95 - i * 0.1))
            for i in range(len(documents))
        ]


@pytest.fixture()
def qwen3_env() -> Generator[dict[str, Any], None, None]:
    clear_all_recommendation_caches()
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    bm25_mgr = BM25IndexManager()
    emb = _CountingEmbedder()
    rr = _CountingReranker()

    async def _override_db():
        with SessionLocal() as s:
            yield _AsyncSqliteAdapter(s)

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_bm25_manager] = lambda: bm25_mgr
    app.dependency_overrides[get_resume_embedding_provider] = lambda: emb
    app.dependency_overrides[get_reranker_provider] = lambda: rr

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "SessionLocal": SessionLocal,
                "embedder": emb,
                "reranker": rr,
            }
    finally:
        app.dependency_overrides.clear()
        clear_all_recommendation_caches()
        engine.dispose()


def test_compact_reranker_doc_truncation_keeps_core_sections() -> None:
    boilerplate = "学校历史悠久，校园风光秀丽，现有教职工三千余人。" * 120
    core_duty = "岗位职责：负责 Python FastAPI 微服务与 LangGraph 智能体系统研发。"
    core_req = "任职要求：2027届本科及以上学历，熟悉 PostgreSQL 与 Docker。"
    long_job = Job(
        title="AI 应用后端工程师",
        company_name="示例高校科技研究院",
        city="重庆",
        degree_requirement="本科及以上",
        description_clean=f"{boilerplate}\n{core_duty}\n{core_req}",
        description_chunks=[
            {"chunk_id": "c1", "text": boilerplate},
            {"chunk_id": "c2", "text": core_duty},
            {"chunk_id": "c3", "text": core_req},
        ],
    )
    compact = build_compact_reranker_doc(long_job)
    assert len(compact) <= DEFAULT_RERANKER_MAX_CHARS
    assert "AI 应用后端工程师" in compact
    assert "重庆" in compact
    assert "本科及以上" in compact
    assert "Python FastAPI" in compact
    assert "PostgreSQL" in compact

    # Regression: standalone heading chunks ("岗位职责：") must pull subsequent bullet chunks
    heading_split_job = Job(
        title="AI Agent 开发工程师",
        company_name="星辰科技",
        city="北京",
        degree_requirement="本科及以上",
        description_clean="岗位职责：\n1. 设计多智能体工作流。\n任职要求：\n熟悉 LangGraph 与 FastAPI。",
        description_chunks=[
            {"chunk_id": "c1", "text": "公司简介：一家专注人工智能的企业。"},
            {"chunk_id": "c2", "text": "岗位职责："},
            {"chunk_id": "c3", "text": "1. 设计多智能体工作流与 RAG 检索系统。"},
            {"chunk_id": "c4", "text": "任职要求："},
            {"chunk_id": "c5", "text": "熟悉 LangGraph、Python 与 FastAPI。"},
        ],
    )
    compact_split = build_compact_reranker_doc(heading_split_job)
    assert len(compact_split) <= DEFAULT_RERANKER_MAX_CHARS
    assert "多智能体工作流" in compact_split
    assert "LangGraph" in compact_split


def test_dual_space_vector_isolation_and_calibration() -> None:
    # Calibration check: Qwen3-8B pos=0.520 must calibrate clearly higher than neg=0.431
    assert _calibrate_embedding_cosine(0.520, "Qwen/Qwen3-Embedding-8B") > (
        _calibrate_embedding_cosine(0.431, "Qwen/Qwen3-Embedding-8B") + 0.12
    )

    user = UserProfile(
        id=uuid.uuid4(),
        username="dual_space_u",
        education_level="本科",
        target_categories=["tech_rd"],
    )
    resume = Resume(
        id=uuid.uuid4(),
        user_id=user.id,
        file_name="cv.pdf",
        file_type="pdf",
        file_hash="hash_ds",
        major="计算机科学与技术",
        resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python FastAPI"}],
        parsed_profile={"extracted_skills": ["Python", "FastAPI"]},
    )
    # Give resume vector in Qwen3-8B space = unit_vec(0)
    resume.embeddings = [
        ResumeEmbedding(
            resume_id=resume.id,
            chunk_id="outbound_summary",
            model_name="Qwen/Qwen3-Embedding-8B",
            embedding=_unit_vec(0),
        )
    ]

    # Job has orthogonal vector in Qwen3-8B (unit_vec(1)) and identical in BGE-M3 (unit_vec(0))
    job = Job(
        id=uuid.uuid4(),
        title="后端开发工程师",
        category="tech_rd",
        description_clean="Python FastAPI",
        source_type="single_job",
        extraction_status="extracted",
        is_active=True,
    )
    job.job_skills = []
    job.embeddings = [
        JobEmbedding(
            job_id=job.id,
            embedding_type="full",
            chunk_id="full",
            chunk_text="Python FastAPI",
            model_name="BAAI/bge-m3",
            embedding=_unit_vec(0),
        ),
        JobEmbedding(
            job_id=job.id,
            embedding_type="full",
            chunk_id="full",
            chunk_text="Python FastAPI",
            model_name="Qwen/Qwen3-Embedding-8B",
            embedding=_unit_vec(1),
        ),
    ]

    bd_qwen, _, _, _ = compute_job_match_breakdown(
        job=job,
        resume=resume,
        user=user,
        active_embedding_model="Qwen/Qwen3-Embedding-8B",
    )
    # Must ONLY read Qwen3-8B orthogonal vector (sim=0.0 -> low s_semantic), NOT leak BGE-M3 (sim=1.0)!
    assert bd_qwen.s_semantic < 0.25


def test_two_layer_cache_pagination_invalidation_and_guest_skip(
    qwen3_env: dict[str, Any],
) -> None:
    client: TestClient = qwen3_env["client"]
    SessionLocal = qwen3_env["SessionLocal"]
    emb: _CountingEmbedder = qwen3_env["embedder"]
    rr: _CountingReranker = qwen3_env["reranker"]

    long_tail = "通用校园公告背景介绍内容。" * 150
    with SessionLocal() as s:
        user = UserProfile(
            username="demo_student",
            education_level="本科",
            graduation_cohort="2027届",
            target_categories=["tech_rd"],
            target_cities=["重庆"],
        )
        s.add(user)
        s.flush()

        resume = Resume(
            user_id=user.id,
            file_name="cv_cache.pdf",
            file_type="pdf",
            file_hash="hash_cache_1",
            major="计算机科学与技术",
            graduation_cohort="2027届",
            resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python FastAPI LangGraph"}],
            parsed_profile={"extracted_skills": ["Python", "FastAPI", "LangGraph"]},
        )
        s.add(resume)
        s.flush()

        jobs = []
        for idx in range(3):
            j = Job(
                title=f"AI 后端研发岗位 {idx + 1}",
                company_name=f"科技公司 {idx + 1}",
                city="重庆",
                category="tech_rd",
                degree_requirement="本科及以上",
                source_type="single_job",
                extraction_status="extracted",
                description_clean=f"{long_tail}\n岗位职责：负责 Python FastAPI 开发。",
                description_chunks=[
                    {"chunk_id": "c1", "text": long_tail},
                    {"chunk_id": "c2", "text": "岗位职责：负责 Python FastAPI 开发。"},
                ],
                is_active=True,
                updated_at=datetime.now(timezone.utc),
            )
            s.add(j)
            s.flush()
            s.add(
                JobEmbedding(
                    job_id=j.id,
                    embedding_type="full",
                    chunk_id="full",
                    chunk_text=j.title,
                    model_name="Qwen/Qwen3-Embedding-8B",
                    embedding=_unit_vec(0),
                )
            )
            jobs.append(j)
        s.commit()
        user_id = str(user.id)
        resume_id = str(resume.id)

    # 1. Unauthenticated guest requests MUST trigger 0 Reranker & 0 Embedding calls
    assert client.get("/api/jobs").status_code == 200
    r_guest = client.post("/api/recommendations", json={"resume_id": resume_id, "top_k": 2})
    assert r_guest.status_code == 200
    assert r_guest.json()["reranker_used"] is False
    assert rr.calls == 0
    assert emb.query_calls == 0

    clear_all_recommendation_caches()
    headers = {"X-User-Id": user_id}

    # 2. Cold authenticated request: calls embed_query=1, rerank=1, docs truncated <= 480 chars
    r_cold = client.post(
        "/api/recommendations",
        json={"resume_id": resume_id, "top_k": 2, "offset": 0},
        headers=headers,
    )
    assert r_cold.status_code == 200
    b_cold = r_cold.json()
    assert b_cold["cache_hit"] is False
    assert b_cold["reranker_used"] is True
    assert len(b_cold["primary_items"]) == 2
    assert emb.query_calls == 1
    assert rr.calls == 1
    assert all(len(doc) <= DEFAULT_RERANKER_MAX_CHARS for doc in rr.last_docs)
    assert rr.last_docs and all("负责 Python FastAPI 开发" in doc for doc in rr.last_docs)

    # 3. Repeat identical request: hits cache (0 extra Embedding/Reranker calls)
    r_warm = client.post(
        "/api/recommendations",
        json={"resume_id": resume_id, "top_k": 2, "offset": 0},
        headers=headers,
    )
    assert r_warm.status_code == 200
    assert r_warm.json()["cache_hit"] is True
    assert emb.query_calls == 1
    assert rr.calls == 1

    # 4. Pagination slice reuse (`offset=2, top_k=2`) -> still cache_hit=True & returns 3rd item!
    r_page2 = client.post(
        "/api/recommendations",
        json={"resume_id": resume_id, "top_k": 2, "offset": 2},
        headers=headers,
    )
    assert r_page2.status_code == 200
    b_page2 = r_page2.json()
    assert b_page2["cache_hit"] is True
    assert len(b_page2["primary_items"]) == 1
    assert emb.query_calls == 1
    assert rr.calls == 1

    # 5. Resume content update invalidates BOTH caches -> re-embeds & re-reranks
    with SessionLocal() as s:
        res_row = s.get(Resume, uuid.UUID(resume_id))
        assert res_row is not None
        res_row.resume_chunks = [
            {"chunk_id": "r1", "section": "skills", "text": "Python FastAPI Docker Kubernetes"}
        ]
        # Mirror PATCH /api/resumes/{id}: clear stale stored embeddings on content edit
        s.query(ResumeEmbedding).filter(ResumeEmbedding.resume_id == res_row.id).delete()
        s.commit()

    r_after_resume = client.post(
        "/api/recommendations",
        json={"resume_id": resume_id, "top_k": 2, "offset": 0},
        headers=headers,
    )
    assert r_after_resume.status_code == 200
    assert r_after_resume.json()["cache_hit"] is False
    assert emb.query_calls == 2
    assert rr.calls == 2

    # 6. Job corpus update invalidates result cache (QueryVectorCache still hits!)
    with SessionLocal() as s:
        new_j = Job(
            title="新增 AI 系统工程师",
            company_name="新公司",
            city="重庆",
            category="tech_rd",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="岗位职责：Python 系统开发",
            is_active=True,
            updated_at=datetime.now(timezone.utc) + timedelta(seconds=5),
        )
        s.add(new_j)
        s.commit()

    r_after_job = client.post(
        "/api/recommendations",
        json={"resume_id": resume_id, "top_k": 2, "offset": 0},
        headers=headers,
    )
    assert r_after_job.status_code == 200
    assert r_after_job.json()["cache_hit"] is False
    assert emb.query_calls == 2  # Query vector cache STILL hit!
    assert rr.calls == 3  # Result cache invalidated & reranked!


def test_reranker_candidate_limit_and_text_resume_upload(
    qwen3_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app.core.config import get_settings

    client: TestClient = qwen3_env["client"]
    SessionLocal = qwen3_env["SessionLocal"]
    rr: _CountingReranker = qwen3_env["reranker"]

    # Override limit to 4 and ensure Reranker receives strictly <= 4 docs
    monkeypatch.setenv("RERANKER_CANDIDATE_LIMIT", "4")
    get_settings.cache_clear()
    try:
        with SessionLocal() as s:
            user = UserProfile(
                username="mobile_text_user",
                education_level="本科",
                graduation_cohort="2027届",
                target_categories=["tech_rd"],
                target_cities=["重庆"],
            )
            s.add(user)
            s.flush()
            for idx in range(10):
                s.add(
                    Job(
                        title=f"全栈研发工程师 {idx + 1}",
                        company_name=f"示例公司 {idx + 1}",
                        city="重庆",
                        category="tech_rd",
                        source_type="single_job",
                        extraction_status="extracted",
                        description_clean="熟悉 Python FastAPI React PostgreSQL Docker。",
                        is_active=True,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
            s.commit()
            user_id = str(user.id)

        headers = {"X-User-Id": user_id}
        r_up = client.post(
            "/api/resumes/upload-text",
            json={
                "text": (
                    "姓名：张三 | 13800138000 | zhangsan@example.com\n"
                    "教育背景\n西南大学 计算机科学与技术 本科 2027届\n"
                    "专业技能\n熟练掌握 Python、FastAPI、PostgreSQL、React 与 Docker。"
                ),
                "version_label": "手机端粘贴版",
            },
            headers=headers,
        )
        assert r_up.status_code == 200
        up_data = r_up.json()
        assert up_data["is_active"] is True
        assert up_data["file_type"] == "txt"
        assert up_data["version_label"] == "手机端粘贴版"
        # PII scrubbed from stored chunks
        joined = "\n".join(c["text"] for c in up_data["resume_chunks"])
        assert "13800138000" not in joined
        assert "zhangsan@example.com" not in joined

        r_rec = client.post(
            "/api/recommendations",
            json={"resume_id": up_data["id"], "top_k": 10, "offset": 0},
            headers=headers,
        )
        assert r_rec.status_code == 200
        assert r_rec.json()["reranker_used"] is True
        assert len(rr.last_docs) == 4
        # Full Top-10 still returned via RRF tail fusion
        assert len(r_rec.json()["primary_items"]) == 10
    finally:
        get_settings.cache_clear()


def test_waterline_category_sum_and_full_recommendation_pagination(
    qwen3_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app.core.config import get_settings

    client: TestClient = qwen3_env["client"]
    SessionLocal = qwen3_env["SessionLocal"]
    rr: _CountingReranker = qwen3_env["reranker"]

    monkeypatch.setenv("RERANKER_CANDIDATE_LIMIT", "5")
    get_settings.cache_clear()
    try:
        with SessionLocal() as s:
            user = UserProfile(
                username="pager_user",
                education_level="本科",
                graduation_cohort="2027届",
                target_categories=["tech_rd"],
                target_cities=["重庆"],
            )
            s.add(user)
            s.flush()
            resume = Resume(
                user_id=user.id,
                file_name="cv_pager.pdf",
                file_type="pdf",
                file_hash="hash_pager_1",
                major="计算机科学与技术",
                graduation_cohort="2027届",
                resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python FastAPI"}],
                parsed_profile={"extracted_skills": ["Python", "FastAPI"]},
            )
            s.add(resume)
            s.flush()

            # 55 tech_rd jobs + 2 legacy NULL category jobs
            for idx in range(55):
                s.add(
                    Job(
                        title=f"后端开发工程师 {idx + 1}",
                        company_name=f"科技公司 {idx + 1}",
                        city="重庆",
                        category="tech_rd",
                        source_type="single_job",
                        extraction_status="extracted",
                        description_clean="熟悉 Python FastAPI PostgreSQL。",
                        is_active=True,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
            for idx in range(2):
                s.add(
                    Job(
                        title=f"历史未分类岗位 {idx + 1}",
                        company_name="历史单位",
                        category=None,
                        source_type="campus_announcement",
                        extraction_status="pending",
                        description_clean="综合招聘公告内容。",
                        is_active=True,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
            s.commit()
            user_id = str(user.id)
            resume_id = str(resume.id)

        # 1. Waterline category counts must sum EXACTLY to total_active_jobs (57)
        wl = client.get("/api/meta/waterline")
        assert wl.status_code == 200
        wl_data = wl.json()
        assert wl_data["total_active_jobs"] == 57
        cat_sum = sum(c["active_job_count"] for c in wl_data["categories"])
        assert cat_sum == wl_data["total_active_jobs"]
        cat_map = {c["code"]: c["active_job_count"] for c in wl_data["categories"]}
        assert cat_map["tech_rd"] == 55
        assert cat_map["uncategorized"] == 2

        # 2. Recommended mode paginates ALL 55 tech_rd jobs with Reranker capped at 5
        headers = {"X-User-Id": user_id}
        p1 = client.post(
            "/api/recommendations",
            json={"resume_id": resume_id, "category": "tech_rd", "top_k": 20, "offset": 0},
            headers=headers,
        )
        assert p1.status_code == 200
        d1 = p1.json()
        assert d1["cache_hit"] is False
        assert d1["total_matched"] == 55
        assert d1["total_primary"] == 55
        assert d1["has_more"] is True
        assert len(d1["primary_items"]) == 20
        assert rr.calls == 1
        assert len(rr.last_docs) == 5

        p2 = client.post(
            "/api/recommendations",
            json={"resume_id": resume_id, "category": "tech_rd", "top_k": 20, "offset": 20},
            headers=headers,
        )
        assert p2.status_code == 200
        d2 = p2.json()
        assert d2["cache_hit"] is True
        assert d2["total_primary"] == 55
        assert d2["has_more"] is True
        assert len(d2["primary_items"]) == 20
        assert rr.calls == 1

        p3 = client.post(
            "/api/recommendations",
            json={"resume_id": resume_id, "category": "tech_rd", "top_k": 20, "offset": 40},
            headers=headers,
        )
        assert p3.status_code == 200
        d3 = p3.json()
        assert d3["cache_hit"] is True
        assert d3["total_primary"] == 55
        assert d3["has_more"] is False
        assert len(d3["primary_items"]) == 15
        assert rr.calls == 1

        all_ids = [
            it["job_id"]
            for page in (d1["primary_items"], d2["primary_items"], d3["primary_items"])
            for it in page
        ]
        assert len(all_ids) == 55
        assert len(set(all_ids)) == 55
    finally:
        get_settings.cache_clear()


class _StubRerankClient:
    def __init__(self) -> None:
        self.payload: Any = None
        self.calls: list[tuple[str, float]] = []

    async def post(self, url, *, json, headers, timeout):
        self.calls.append((url, timeout))
        return self

    def raise_for_status(self) -> None:
        pass

    def json(self) -> Any:
        return self.payload


@pytest.mark.asyncio
async def test_shared_rerank_client_validates_entire_response(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _StubRerankClient()
    monkeypatch.setattr(reranker, "get_http_client", lambda: client)
    safe = reranker.SafeReranker(reranker.SiliconFlowRerankerProvider(
        api_key="test", base_url="https://offline.invalid/", timeout_seconds=1.25,
    ))
    valid = {"index": 0, "relevance_score": 0.8}
    invalid = [None, [], {}, {"results": {}}, {"results": []}]
    for row in (None, {}, valid, {"index": 1}, {"index": 1, "relevance_score": None},
                {"index": 1, "relevance_score": "NaN"}, {"index": 1, "relevance_score": "inf"},
                {**valid, "index": -1}, {**valid, "index": 2}, {**valid, "index": 1.5},
                {**valid, "index": True}):
        invalid.append({"results": [valid, row]})
    for client.payload in invalid:
        result = await safe.rerank_or_fallback("query", ["doc1", "doc2"])
        assert result.reranker_fallback and result.fallback_notice
        assert not result.reranker_used and result.scores is None
    client.payload = {"results": [valid, {"index": "1", "relevance_score": "-2.1"}]}
    result = await safe.rerank_or_fallback("query", ["doc1", "doc2"])
    assert result.scores == [RerankScore(0, 0.8), RerankScore(1, -2.1)]
    assert client.calls == [("https://offline.invalid/rerank", 1.25)] * (len(invalid) + 1)


def test_short_fallback_cache_isolated_and_recovers(
    qwen3_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    client = qwen3_env["client"]
    with qwen3_env["SessionLocal"]() as s:
        user = UserProfile(username="fallback_user")
        s.add(user)
        s.flush()
        resume = Resume(
            user_id=user.id, file_name="cv.txt", file_type="txt", file_hash="fallback",
            resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python"}],
        )
        s.add_all([resume, Job(title="Python", description_clean="Python", source_type="single_job")])
        s.commit()
        headers = {"X-User-Id": str(user.id)}
        body = {"resume_id": str(resume.id), "top_k": 1}

    http = _StubRerankClient()
    monkeypatch.setattr(reranker, "get_http_client", lambda: http)
    now = recommender.time.monotonic()
    monkeypatch.setattr(recommender, "time", SimpleNamespace(
        monotonic=lambda: now, perf_counter=recommender.time.perf_counter,
    ))
    # As in production, each request gets a fresh provider instance.
    endpoint = "https://a.invalid"
    app.dependency_overrides[get_reranker_provider] = lambda: reranker.SiliconFlowRerankerProvider(
        api_key="test", base_url=endpoint,
    )

    def request():
        return client.post("/api/recommendations", json=body, headers=headers).json()

    cold = request()
    assert cold["reranker_fallback"] and cold["fallback_notice"] and not cold["cache_hit"]
    cached = request()
    assert cached["cache_hit"] and cached["fallback_notice"] == cold["fallback_notice"]
    assert len(http.calls) == 1
    http.payload = {"results": [{"index": 0, "relevance_score": 0.9}]}
    endpoint = "https://b.invalid"
    assert request()["reranker_used"] and len(http.calls) == 2
    endpoint = "https://a.invalid"
    now += 11
    recovered = request()
    assert recovered["reranker_used"] and not recovered["reranker_fallback"]
    assert not recovered["cache_hit"] and request()["cache_hit"] and len(http.calls) == 3


def test_full_pool_off_thread_without_reranker_or_vectors(
    qwen3_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app.models.skill import JobSkill
    from backend.app.services.retriever import BM25JobIndex

    client = qwen3_env["client"]
    app.dependency_overrides[get_reranker_provider] = lambda: None
    app.dependency_overrides[get_resume_embedding_provider] = lambda: None
    with qwen3_env["SessionLocal"]() as s:
        user = UserProfile(username="full_pool", available_months=2)
        s.add(user)
        s.flush()
        resume = Resume(
            user_id=user.id, file_name="resume.txt", file_type="txt", file_hash="full_pool",
            resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python"}],
            parsed_profile={"extracted_skills": ["Python"]},
        )
        s.add(resume)
        # Exercise the large-set SQL branch as well as the tail beyond 200.
        s.add_all(Job(title="Sales", source_type="single_job", description_clean="Sales")
                  for _ in range(901))
        for months in ("3", "三至六个月"):
            job = Job(
                title="Python", source_type="single_job", description_clean="Python",
                extracted_payload={"hard_requirements": {"min_internship_months": {
                    "raw_value": months, "evidence": {"status": "verified"},
                }}},
                job_skills=[JobSkill(raw_skill_name="Python", requirement_type="mandatory")],
            )
            s.add(job)
        s.commit()
        unknown_id = str(job.id)
        headers = {"X-User-Id": str(user.id)}
        body = {"resume_id": str(resume.id), "top_k": 5}

    sql_threads: set[int] = set()
    sql: list[str] = []
    cpu_threads: dict[str, int] = {}
    execute = _AsyncSqliteAdapter.execute
    search = BM25JobIndex.search
    tokenize = recommender._meaningful_tokens
    tokenized: list[str] = []

    async def trace_sql(self, statement, *args, **kwargs):
        sql_threads.add(threading.get_ident())
        sql.append(str(statement))
        return await execute(self, statement, *args, **kwargs)

    def trace_search(*args, **kwargs):
        cpu_threads["search"] = threading.get_ident()
        return search(*args, **kwargs)

    def trace_tokens(text):
        cpu_threads["scoring"] = threading.get_ident()
        tokenized.append(text)
        return tokenize(text)

    monkeypatch.setattr(_AsyncSqliteAdapter, "execute", trace_sql)
    monkeypatch.setattr(BM25JobIndex, "search", trace_search)
    monkeypatch.setattr(recommender, "_meaningful_tokens", trace_tokens)
    first = client.post("/api/recommendations", json=body, headers=headers).json()
    assert first["total_matched"] == 903 and first["total_primary"] == 902
    assert first["gated_out_items"][0]["gate_checks"][-1]["status"] == "fail"
    item = first["primary_items"][0]
    assert item["job_id"] == unknown_id and item["matched_skills"] == ["Python"]
    assert item["gate_checks"][-1]["status"] == "unknown" and item["unknown_reasons"]
    assert tokenized.count("[skills] Python\nPython") == 1
    assert set(cpu_threads) == {"search", "scoring"}
    assert sql_threads and sql_threads.isdisjoint(cpu_threads.values())
    assert not any(field in stmt for stmt in sql for field in (
        "jobs.description_chunks", "job_sources.raw_content", "job_skills.evidence_quote",
        "FROM resume_embeddings", "FROM job_embeddings",
    ))
    last = client.post("/api/recommendations", json={**body, "offset": 900}, headers=headers).json()
    assert last["cache_hit"] and not last["has_more"] and len(last["primary_items"]) == 2
    detail = client.get(
        f"/api/recommendations/{unknown_id}/evidence",
        params={"resume_id": body["resume_id"]}, headers=headers,
    ).json()
    assert detail["gate_checks"] == item["gate_checks"]
    assert detail["score_breakdown"] == item["score_breakdown"]


def test_combined_skill_regex_equivalence_and_boundaries() -> None:
    import re
    from backend.app.services.pii_sanitizer import extract_resume_skills, load_skill_alias_map

    alias_map, sorted_keys = load_skill_alias_map()
    assert len(sorted_keys) > 0

    def _reference_extract(text: str) -> set[str]:
        found: set[str] = set()
        for term in sorted_keys:
            esc = re.escape(term)
            pref = r"(?<![A-Za-z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
            suff = r"(?![A-Za-z0-9_+.#])" if term[-1].isascii() and term[-1].isalnum() else ""
            if re.search(f"{pref}{esc}{suff}", text, flags=re.IGNORECASE):
                found.add(alias_map[term])
        return found

    samples = [
        "熟悉 C++、C#、.NET、Node.js、JavaScript、TypeScript、Python、FastAPI、LangGraph、PyTorch、SQL、Docker、PostgreSQL、Go、R、AI",
        "This is going to be a careful English test about air quality, car, reactively, javascripting, and pythonic coding.",
        "财务分析、审计、税务筹划、CPA、Office办公、新媒体运营、用户增长、临床试验、GMP、平面设计、UI设计",
        "熟悉Java与JavaScript，了解C/C++开发，掌握React和Vue.js框架，有RAG与大模型Agent开发经验。",
        "",
    ]
    for sample in samples:
        actual = extract_resume_skills(sample)
        expected = _reference_extract(sample)
        assert set(actual) == expected, f"Mismatch on sample={sample!r}: {set(actual) ^ expected}"
        assert len(actual) == len(set(actual))

    # Explicit false-positive guard on short English words
    fp_skills = set(
        extract_resume_skills("I am going to read about air care and reactively refactor code.")
    )
    assert not ({"Go", "R", "C", "AI"} & fp_skills)


def test_bm25_filter_isolation_and_corpus_version_invalidation(
    qwen3_env: dict[str, Any],
) -> None:
    from backend.app.services.retriever import get_bm25_manager

    client: TestClient = qwen3_env["client"]
    SessionLocal = qwen3_env["SessionLocal"]
    bm25_mgr = app.dependency_overrides[get_bm25_manager]()

    with SessionLocal() as s:
        user = UserProfile(
            username="bm25_iso_user",
            education_level="本科",
            graduation_cohort="2027届",
            target_categories=["tech_rd"],
        )
        s.add(user)
        s.flush()
        resume = Resume(
            user_id=user.id,
            file_name="cv_iso.pdf",
            file_type="pdf",
            file_hash="hash_bm25_iso",
            major="计算机科学与技术",
            resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python FastAPI"}],
            parsed_profile={"extracted_skills": ["Python", "FastAPI"]},
        )
        s.add(resume)
        j_tech = Job(
            title="Python 后端开发",
            company_name="A科技",
            category="tech_rd",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="负责 Python 服务开发。",
            is_active=True,
            updated_at=datetime.now(timezone.utc),
        )
        j_fin = Job(
            title="财务审计专员",
            company_name="B财务",
            category="finance_accounting",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="负责合并报表审计。",
            is_active=True,
            updated_at=datetime.now(timezone.utc),
        )
        s.add_all([j_tech, j_fin])
        s.commit()
        user_id = str(user.id)
        resume_id = str(resume.id)
        tech_id = str(j_tech.id)
        fin_id = str(j_fin.id)

    # First request is category-filtered -> global BM25 MUST STILL index BOTH jobs!
    r1 = client.post(
        "/api/recommendations",
        json={"resume_id": resume_id, "category": "tech_rd", "top_k": 10},
        headers={"X-User-Id": user_id},
    )
    assert r1.status_code == 200
    assert bm25_mgr.current_index is not None
    assert tech_id in bm25_mgr.current_index._doc_ids
    assert fin_id in bm25_mgr.current_index._doc_ids
    v1 = bm25_mgr.version

    # Insert new job with newer updated_at -> corpus_version changes -> BM25 rebuilds
    with SessionLocal() as s:
        j_new = Job(
            title="新媒体运营专员",
            company_name="C传媒",
            category="ops_marketing",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="负责公众号增长。",
            is_active=True,
            updated_at=datetime.now(timezone.utc) + timedelta(seconds=10),
        )
        s.add(j_new)
        s.commit()
        new_id = str(j_new.id)

    r2 = client.post(
        "/api/recommendations",
        json={"resume_id": resume_id, "category": "ops_marketing", "top_k": 10},
        headers={"X-User-Id": user_id},
    )
    assert r2.status_code == 200
    assert bm25_mgr.version != v1
    assert new_id in bm25_mgr.current_index._doc_ids


@pytest.mark.asyncio
async def test_single_flight_coalescing_and_exception_cleanup() -> None:
    import asyncio
    from backend.app.services.rec_cache import AsyncSingleFlight

    sf = AsyncSingleFlight()
    call_count = 0

    async def _slow_ok() -> str:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.05)
        return "ok-value"

    res1, res2 = await asyncio.gather(
        sf.run("same-key", _slow_ok),
        sf.run("same-key", _slow_ok),
    )
    assert call_count == 1
    assert res1[0] == "ok-value"
    assert res2[0] == "ok-value"
    assert {res1[1], res2[1]} == {False, True}
    assert sf.in_flight_count == 0

    # Leader failure MUST clean up slot in `finally` so subsequent calls never deadlock
    should_fail = True

    async def _flaky() -> str:
        if should_fail:
            await asyncio.sleep(0.02)
            raise RuntimeError("boom")
        return "recovered"

    with pytest.raises(RuntimeError, match="boom"):
        await sf.run("fail-key", _flaky)
    assert sf.in_flight_count == 0

    should_fail = False
    val, coalesced = await sf.run("fail-key", _flaky)
    assert val == "recovered"
    assert coalesced is False
    assert sf.in_flight_count == 0
