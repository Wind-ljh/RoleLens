"""100% offline tests for Phase 4C.5 (publish-time filter, staleness flags, company detail API)."""

from __future__ import annotations

import io
import time
import uuid
from collections.abc import Generator, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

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
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.community import CompanyInterviewQuestion, ProductFeedback
from backend.app.models.job import Job, JobEmbedding, JobSource, JobSourceLink
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.skill import JobSkill, Skill
from backend.app.models.user import UserProfile
from backend.app.services.freshness import ASIA_SHANGHAI_TZ, ensure_utc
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


class _MockEmbeddingProvider:
    model = "BAAI/bge-m3"

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [_unit_vec(0) for _ in texts]


class _MockRerankerProvider:
    async def rerank(
        self, query: str, documents: Sequence[str], *, top_n: int | None = None
    ) -> list[RerankScore]:
        del query, top_n
        return [
            RerankScore(index=idx, relevance_score=0.9 - idx * 0.05)
            for idx in range(len(documents))
        ]


@pytest.fixture()
def patch_env() -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    bm25_mgr = BM25IndexManager()
    emb_provider = _MockEmbeddingProvider()
    reranker = _MockRerankerProvider()
    test_settings = Settings(
        ADMIN_API_SECRET="test_admin_secret_phase4c5",
        INGEST_HMAC_SECRET="test_ingest_secret_phase4c5",
        INTERVIEW_QUESTION_REWARD_CREDITS=2,
        INTERVIEW_QUESTION_DAILY_REWARD_CAP=3,
    )

    async def _override_db():
        with SessionLocal() as sync_s:
            yield _AsyncSqliteAdapter(sync_s)

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_bm25_manager] = lambda: bm25_mgr
    app.dependency_overrides[get_resume_embedding_provider] = lambda: emb_provider
    app.dependency_overrides[get_reranker_provider] = lambda: reranker
    app.dependency_overrides[get_settings] = lambda: test_settings

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "SessionLocal": SessionLocal,
                "admin_secret": "test_admin_secret_phase4c5",
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _seed_job_with_source(
    session: Session,
    *,
    title: str,
    company_name: str | None = "示例科技",
    city: str | None = "重庆",
    category: str | None = "后端研发",
    job_pub: datetime | None,
    source_pubs: list[tuple[str, datetime | None]],
    chunks: list[dict[str, str]] | None = None,
    skills: list[str] | None = None,
    is_active: bool = True,
) -> Job:
    job_id = uuid.uuid4()
    desc_chunks = chunks if chunks is not None else [{"chunk_id": "c1", "text": f"{title} Python 后端实习"}]
    desc_clean = "\n".join(c["text"] for c in desc_chunks)

    job = Job(
        id=job_id,
        title=title,
        company_name=company_name,
        city=city,
        category=category,
        source_type="single_job",
        extraction_status="extracted",
        salary_raw="200元/天",
        description_clean=desc_clean,
        description_chunks=desc_chunks,
        published_at=job_pub,
        is_active=is_active,
    )
    session.add(job)
    session.flush()

    for idx, (platform, src_pub) in enumerate(source_pubs):
        src_url = f"https://example.com/{platform}/{job_id}/{idx}"
        src = JobSource(
            id=uuid.uuid4(),
            source_platform=platform,
            source_channel="jobs",
            external_job_id=f"{platform}-{job_id}-{idx}",
            url=src_url,
            url_hash=f"uhash-{job_id}-{idx}",
            raw_title=title,
            raw_content=desc_clean,
            content_hash=f"hash-{job_id}-{idx}",
            published_at=src_pub,
        )
        session.add(src)
        session.flush()
        session.add(
            JobSourceLink(
                job_id=job.id,
                source_id=src.id,
                is_primary=(idx == 0),
            )
        )

    session.add(
        JobEmbedding(
            id=uuid.uuid4(),
            job_id=job.id,
            embedding_type="full",
            chunk_id="full",
            chunk_text=desc_clean,
            model_name="BAAI/bge-m3",
            embedding=_unit_vec(0),
        )
    )

    for sk_name in skills or []:
        sk = session.execute(select(Skill).where(Skill.canonical_name == sk_name)).scalar_one_or_none()
        if sk is None:
            sk = Skill(id=uuid.uuid4(), canonical_name=sk_name, domain="cs")
            session.add(sk)
            session.flush()
        session.add(
            JobSkill(
                id=uuid.uuid4(),
                job_id=job.id,
                skill_id=sk.id,
                raw_skill_name=sk_name,
                requirement_type="mandatory",
                is_required=True,
                verification_status="verified",
            )
        )

    return job


def _seed_user_and_resume(session: Session) -> tuple[UserProfile, Resume]:
    user = UserProfile(
        id=uuid.uuid4(),
        username="demo_user",
        education_level="本科",
        graduation_cohort="2027",
        target_cities=["重庆"],
        target_categories=["后端研发"],
        available_months=3,
    )
    session.add(user)
    session.flush()

    resume = Resume(
        id=uuid.uuid4(),
        user_id=user.id,
        file_name="demo.pdf",
        file_type="pdf",
        file_hash=f"rhash-{uuid.uuid4()}",
        major="计算机科学与技术",
        graduation_cohort="2027",
        resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "Python FastAPI 后端实习"}],
        parsed_profile={"extracted_skills": ["Python"]},
    )
    session.add(resume)
    session.flush()
    session.add(
        ResumeEmbedding(
            id=uuid.uuid4(),
            resume_id=resume.id,
            chunk_id="r1",
            model_name="BAAI/bge-m3",
            embedding=_unit_vec(0),
        )
    )
    return user, resume


def test_published_within_days_filter_and_null_exclusion(patch_env: dict[str, Any]) -> None:
    client: TestClient = patch_env["client"]
    SessionLocal = patch_env["SessionLocal"]
    now_utc = datetime.now(timezone.utc)

    with SessionLocal() as s:
        u, resume = _seed_user_and_resume(s)
        j_2d = _seed_job_with_source(
            s,
            title="Python 实习（2天前）",
            job_pub=now_utc - timedelta(days=2),
            source_pubs=[("v2ex_jobs", now_utc - timedelta(days=2))],
        )
        j_6d = _seed_job_with_source(
            s,
            title="Python 实习（6天前）",
            job_pub=now_utc - timedelta(days=6),
            source_pubs=[("v2ex_jobs", now_utc - timedelta(days=6))],
        )
        j_20d = _seed_job_with_source(
            s,
            title="Python 实习（20天前）",
            job_pub=now_utc - timedelta(days=20),
            source_pubs=[("swu_cqbys", now_utc - timedelta(days=20))],
        )
        j_35d = _seed_job_with_source(
            s,
            title="Python 实习（35天前）",
            job_pub=now_utc - timedelta(days=35),
            source_pubs=[("swu_cqbys", now_utc - timedelta(days=35))],
        )
        j_null = _seed_job_with_source(
            s,
            title="Python 实习（无发布时间）",
            job_pub=None,
            source_pubs=[("swu_cqbys", None)],
        )
        s.commit()

        ids = {
            "2d": str(j_2d.id),
            "6d": str(j_6d.id),
            "20d": str(j_20d.id),
            "35d": str(j_35d.id),
            "null": str(j_null.id),
        }
        resume_id = str(resume.id)
        user_id = str(u.id)

    # 1) GET /api/jobs without published_within_days -> includes ALL 5 (including NULL)
    resp_all = client.get("/api/jobs?page_size=20")
    assert resp_all.status_code == 200
    data_all = resp_all.json()
    assert data_all["total"] == 5
    returned_all_ids = {item["id"] for item in data_all["items"]}
    assert returned_all_ids == set(ids.values())
    null_item = next(it for it in data_all["items"] if it["id"] == ids["null"])
    assert null_item["published_at"] is None
    assert null_item["days_since_published"] is None
    assert null_item["is_potentially_stale"] is False

    # 2) Window checks on GET /api/jobs (3, 7, 30) — null MUST be excluded
    for days, expected_keys in (
        (3, {"2d"}),
        (7, {"2d", "6d"}),
        (30, {"2d", "6d", "20d"}),
    ):
        r = client.get(f"/api/jobs?published_within_days={days}")
        assert r.status_code == 200
        body = r.json()
        expected_ids = {ids[k] for k in expected_keys}
        assert body["total"] == len(expected_ids)
        assert {it["id"] for it in body["items"]} == expected_ids
        assert ids["null"] not in {it["id"] for it in body["items"]}

    # Invalid published_within_days rejected with 422
    assert client.get("/api/jobs?published_within_days=0").status_code == 422
    assert client.get("/api/jobs?published_within_days=-5").status_code == 422

    # 3) Window checks on POST /api/recommendations
    rec_all = client.post(
        "/api/recommendations",
        headers={"X-User-Id": user_id},
        json={"resume_id": resume_id, "top_k": 20},
    )
    assert rec_all.status_code == 200
    rec_all_items = rec_all.json()["primary_items"] + rec_all.json()["gated_out_items"]
    assert {it["job_id"] for it in rec_all_items} == set(ids.values())

    for days, expected_keys in (
        (3, {"2d"}),
        (7, {"2d", "6d"}),
        (30, {"2d", "6d", "20d"}),
    ):
        r_rec = client.post(
            "/api/recommendations",
            headers={"X-User-Id": user_id},
            json={"resume_id": resume_id, "top_k": 20, "published_within_days": days},
        )
        assert r_rec.status_code == 200
        items = r_rec.json()["primary_items"] + r_rec.json()["gated_out_items"]
        assert {it["job_id"] for it in items} == {ids[k] for k in expected_keys}
        assert ids["null"] not in {it["job_id"] for it in items}


def test_multi_source_latest_published_at_no_inflation_and_stale_boundary(
    patch_env: dict[str, Any],
) -> None:
    client: TestClient = patch_env["client"]
    SessionLocal = patch_env["SessionLocal"]

    now_sh = datetime.now(timezone.utc).astimezone(ASIA_SHANGHAI_TZ)
    # Build timestamps aligned to exact Asia/Shanghai calendar day boundaries (noon UTC+8)
    anchor_noon_sh = now_sh.replace(hour=12, minute=0, second=0, microsecond=0)
    ts_5d = (anchor_noon_sh - timedelta(days=5)).astimezone(timezone.utc)
    ts_45d = (anchor_noon_sh - timedelta(days=45)).astimezone(timezone.utc)
    ts_30d = (anchor_noon_sh - timedelta(days=30)).astimezone(timezone.utc)
    ts_31d = (anchor_noon_sh - timedelta(days=31)).astimezone(timezone.utc)

    with SessionLocal() as s:
        u, resume = _seed_user_and_resume(s)
        # Single job with Job.published_at=45d ago, linked to 2 sources: 45d ago & 5d ago
        j_multi = _seed_job_with_source(
            s,
            title="双源聚合同步岗",
            job_pub=ts_45d,
            source_pubs=[("swu_cqbys", ts_45d), ("v2ex_jobs", ts_5d)],
        )
        # Boundary: exactly 30 Asia/Shanghai calendar days -> NOT potentially stale
        j_30 = _seed_job_with_source(
            s,
            title="刚好30天边界岗",
            job_pub=ts_30d,
            source_pubs=[("swu_cqbys", ts_30d)],
        )
        # Boundary: 31 Asia/Shanghai calendar days -> IS potentially stale
        j_31 = _seed_job_with_source(
            s,
            title="31天疑似空挂岗",
            job_pub=ts_31d,
            source_pubs=[("swu_cqbys", ts_31d)],
        )
        s.commit()

        id_multi = str(j_multi.id)
        id_30 = str(j_30.id)
        id_31 = str(j_31.id)
        resume_id = str(resume.id)
        user_id = str(u.id)

    # Filter 7 days: j_multi MUST appear ONCE using its 5-day-old source timestamp
    r7 = client.get("/api/jobs?published_within_days=7")
    assert r7.status_code == 200
    body7 = r7.json()
    assert body7["total"] == 1
    assert len(body7["items"]) == 1
    item_multi = body7["items"][0]
    assert item_multi["id"] == id_multi
    assert ensure_utc(datetime.fromisoformat(item_multi["published_at"])) == ts_5d
    assert item_multi["days_since_published"] == 5
    assert item_multi["is_potentially_stale"] is False

    # Check all jobs for exact 30 vs 31 day staleness boundary on both /api/jobs & /api/recommendations
    r_all = client.get("/api/jobs")
    assert r_all.status_code == 200
    by_id = {it["id"]: it for it in r_all.json()["items"]}
    assert by_id[id_30]["days_since_published"] == 30
    assert by_id[id_30]["is_potentially_stale"] is False
    assert by_id[id_31]["days_since_published"] == 31
    assert by_id[id_31]["is_potentially_stale"] is True

    # Also check GET /api/jobs/{job_id} carries effective published_at & staleness fields
    detail_multi = client.get(f"/api/jobs/{id_multi}")
    assert detail_multi.status_code == 200
    assert detail_multi.json()["days_since_published"] == 5
    assert detail_multi.json()["is_potentially_stale"] is False

    # Also check POST /api/recommendations
    rec = client.post(
        "/api/recommendations",
        headers={"X-User-Id": user_id},
        json={"resume_id": resume_id, "top_k": 10},
    )
    assert rec.status_code == 200
    rec_items = rec.json()["primary_items"] + rec.json()["gated_out_items"]
    rec_by_id = {it["job_id"]: it for it in rec_items}
    assert ensure_utc(datetime.fromisoformat(rec_by_id[id_multi]["published_at"])) == ts_5d
    assert rec_by_id[id_multi]["days_since_published"] == 5
    assert rec_by_id[id_multi]["is_potentially_stale"] is False
    assert rec_by_id[id_30]["is_potentially_stale"] is False
    assert rec_by_id[id_31]["is_potentially_stale"] is True


def test_company_detail_aggregation_anchors_encoding_and_edge_cases(
    patch_env: dict[str, Any],
) -> None:
    client: TestClient = patch_env["client"]
    SessionLocal = patch_env["SessionLocal"]
    now_utc = datetime.now(timezone.utc)
    company_special = "星辰A/B (科技).Co"

    with SessionLocal() as s:
        # Job 1: linked to 2 sources & 3 skills (tests COUNT(DISTINCT jobs.id)), plus split heading + body chunks
        j1 = _seed_job_with_source(
            s,
            title="AI 应用开发工程师",
            company_name=company_special,
            city="重庆",
            category="AI算法",
            job_pub=now_utc - timedelta(days=3),
            source_pubs=[
                ("swu_cqbys", now_utc - timedelta(days=3)),
                ("v2ex_jobs", now_utc - timedelta(days=1)),
            ],
            chunks=[
                {"chunk_id": "c1", "text": "一、公司简介"},
                {
                    "chunk_id": "c2",
                    "text": "星辰A/B (科技).Co 是一家专注于高校大模型与智能检索工具的创新企业。",
                },
                {"chunk_id": "c3", "text": "二、招聘岗位\nAI 应用开发工程师若干名。"},
            ],
            skills=["Python", "FastAPI", "LangGraph"],
        )
        # Job 2: inline "公司介绍：..." chunk, older (>30d -> potentially stale)
        j2 = _seed_job_with_source(
            s,
            title="后端研发实习生",
            company_name=company_special,
            city="成都",
            category="后端研发",
            job_pub=now_utc - timedelta(days=40),
            source_pubs=[("swu_ncss", now_utc - timedelta(days=40))],
            chunks=[
                {
                    "chunk_id": "c1",
                    "text": "公司介绍：研发团队核心成员来自国内外一线高校与实验室，提供导师一对一带教。",
                }
            ],
            skills=["PostgreSQL"],
        )
        # Inactive job should NOT be counted
        _seed_job_with_source(
            s,
            title="已下线历史岗位",
            company_name=company_special,
            city="北京",
            category="测试",
            job_pub=now_utc - timedelta(days=10),
            source_pubs=[("v2ex_jobs", now_utc - timedelta(days=10))],
            is_active=False,
        )
        s.commit()

        j1_id = str(j1.id)
        j2_id = str(j2.id)

    # Query with special characters using params dict
    resp = client.get("/api/companies/detail", params={"name": company_special})
    assert resp.status_code == 200
    body = resp.json()

    assert body["company_name"] == company_special
    # Strictly 2 distinct active jobs (not 2*2 or 3*1 from M:N joins, and excluding inactive job)
    assert body["active_job_count"] == 2
    assert set(body["cities"]) == {"重庆", "成都"}
    assert set(body["categories"]) == {"AI算法", "后端研发"}
    assert set(body["source_platforms"]) == {"swu_cqbys", "v2ex_jobs", "swu_ncss"}

    # Verbatim intro snippets with exact chunk anchors
    assert len(body["intro_snippets"]) == 2
    assert body["intro_snippets"][0] == {
        "source_job_id": j1_id,
        "chunk_id": "c2",
        "text": "星辰A/B (科技).Co 是一家专注于高校大模型与智能检索工具的创新企业。",
    }
    assert body["intro_snippets"][1] == {
        "source_job_id": j2_id,
        "chunk_id": "c1",
        "text": "公司介绍：研发团队核心成员来自国内外一线高校与实验室，提供导师一对一带教。",
    }

    # Active jobs ordered by effective published_at DESC NULLS LAST (j1 is 1 day ago, j2 is 40 days ago)
    assert [it["id"] for it in body["active_jobs"]] == [j1_id, j2_id]
    assert body["active_jobs"][0]["is_potentially_stale"] is False
    assert body["active_jobs"][1]["is_potentially_stale"] is True

    # Deterministic URL-encoded community search links
    links_by_plat = {lk["platform"]: lk["url"] for lk in body["community_search_links"]}
    assert set(links_by_plat.keys()) == {"xiaohongshu", "nowcoder", "zhihu", "tianyancha"}
    assert "%2F" in links_by_plat["tianyancha"]
    assert "%28" in links_by_plat["tianyancha"]
    assert unquote(links_by_plat["tianyancha"]).endswith(company_special)
    assert "实习" in unquote(links_by_plat["xiaohongshu"])
    assert "校招" in unquote(links_by_plat["nowcoder"])
    assert "怎么样" in unquote(links_by_plat["zhihu"])
    assert "第三方" in body["disclaimer"]

    # Zero-match company -> 200 OK graceful empty payload with usable links
    zero_resp = client.get("/api/companies/detail", params={"name": "完全不存在的公司XYZ"})
    assert zero_resp.status_code == 200
    zero_body = zero_resp.json()
    assert zero_body["active_job_count"] == 0
    assert zero_body["intro_snippets"] == []
    assert zero_body["active_jobs"] == []
    assert len(zero_body["community_search_links"]) == 4
    assert zero_body["disclaimer"]

    # Empty / whitespace / missing name -> 422
    assert client.get("/api/companies/detail", params={"name": ""}).status_code == 422
    assert client.get("/api/companies/detail", params={"name": "   \t "}).status_code == 422
    assert client.get("/api/companies/detail").status_code == 422


def _make_docx_bytes(lines: Sequence[str]) -> bytes:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_multi_resume_version_management_and_profile_target_job_types(
    patch_env: dict[str, Any],
) -> None:
    client: TestClient = patch_env["client"]

    docx_a = _make_docx_bytes(["教育背景", "西南大学 本科", "专业技能", "Python FastAPI SQL"])
    docx_b = _make_docx_bytes(["教育背景", "西南大学 计算机", "专业技能", "Python LangGraph BGE-M3 Docker"])

    # 1. Upload Resume A without explicit version_label -> falls back to stem, active=True
    r_up_a = client.post(
        "/api/resumes/upload",
        files={
            "file": (
                "my_first_resume.docx",
                docx_a,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"major": "软件工程", "graduation_cohort": "2027"},
    )
    assert r_up_a.status_code == 200
    a_data = r_up_a.json()
    id_a = a_data["id"]
    assert a_data["version_label"] == "my_first_resume"
    assert a_data["is_active"] is True

    # Ensure deterministic created_at ordering if timestamps fall in same tick
    time.sleep(0.02)

    # 2. Upload Resume B with explicit version_label -> B becomes active, A deactivated
    r_up_b = client.post(
        "/api/resumes/upload",
        files={
            "file": (
                "algo_cv_2027.docx",
                docx_b,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"version_label": "后端实习专版", "graduation_cohort": "2027"},
    )
    assert r_up_b.status_code == 200
    b_data = r_up_b.json()
    id_b = b_data["id"]
    assert b_data["version_label"] == "后端实习专版"
    assert b_data["is_active"] is True

    # 3. GET /api/resumes -> ordered by is_active DESC, created_at DESC; B is active
    r_list = client.get("/api/resumes")
    assert r_list.status_code == 200
    list_body = r_list.json()
    assert list_body["total"] == 2
    assert [it["id"] for it in list_body["items"]] == [id_b, id_a]
    assert list_body["items"][0]["is_active"] is True
    assert list_body["items"][1]["is_active"] is False
    assert list_body["items"][0]["skills_count"] >= 2

    # 4. POST /api/resumes/{id_a}/activate -> atomically activates A and deactivates B
    r_act_a = client.post(f"/api/resumes/{id_a}/activate")
    assert r_act_a.status_code == 200
    assert r_act_a.json()["is_active"] is True

    r_list_after_act = client.get("/api/resumes").json()
    assert [it["id"] for it in r_list_after_act["items"]] == [id_a, id_b]
    assert r_list_after_act["items"][0]["is_active"] is True
    assert r_list_after_act["items"][1]["is_active"] is False

    # Activate nonexistent resume -> 404
    assert client.post(f"/api/resumes/{uuid.uuid4()}/activate").status_code == 404

    # 5. PATCH /api/resumes/{id_a} updates version_label
    r_patch = client.patch(
        f"/api/resumes/{id_a}",
        json={"version_label": "通用投递版 v2"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["version_label"] == "通用投递版 v2"

    # 6. DELETE active Resume A -> auto-promotes B as new_active_resume_id
    r_del_a = client.delete(f"/api/resumes/{id_a}")
    assert r_del_a.status_code == 200
    del_a_body = r_del_a.json()
    assert del_a_body["db_deleted"] is True
    assert del_a_body["new_active_resume_id"] == id_b

    r_list_after_del = client.get("/api/resumes").json()
    assert r_list_after_del["total"] == 1
    assert r_list_after_del["items"][0]["id"] == id_b
    assert r_list_after_del["items"][0]["is_active"] is True

    # 7. DELETE remaining Resume B -> leaves empty list & new_active_resume_id=None
    r_del_b = client.delete(f"/api/resumes/{id_b}")
    assert r_del_b.status_code == 200
    assert r_del_b.json()["new_active_resume_id"] is None
    assert client.get("/api/resumes").json()["total"] == 0

    # 8. Profile target_job_types PATCH & GET
    r_prof_patch = client.patch(
        "/api/profile",
        json={"target_job_types": ["intern", "remote", "intern"]},
    )
    assert r_prof_patch.status_code == 200
    assert r_prof_patch.json()["target_job_types"] == ["intern", "remote"]
    r_prof_get = client.get("/api/profile")
    assert r_prof_get.status_code == 200
    assert r_prof_get.json()["target_job_types"] == ["intern", "remote"]


def test_apply_channels_extraction_in_job_detail_and_match_evidence(
    patch_env: dict[str, Any],
) -> None:
    client: TestClient = patch_env["client"]
    SessionLocal = patch_env["SessionLocal"]
    now_utc = datetime.now(timezone.utc)

    with SessionLocal() as s:
        u, resume = _seed_user_and_resume(s)
        chunks = [
            {
                "chunk_id": "c1",
                "text": "岗位职责：负责后端服务开发。宣传海报：https://cdn.example.com/poster.PNG 与样式 https://cdn.example.com/style.css。",
            },
            {
                "chunk_id": "c2",
                "text": "投递方式：请登录网申地址 https://careers.example.com/apply?job=42，或发送简历至 HR@Example.com 和 campus.recruiting@swu.edu.cn。",
            },
        ]
        job = _seed_job_with_source(
            s,
            title="Python 后端实习生（含网申及邮箱）",
            company_name="明智科技",
            job_pub=now_utc - timedelta(days=1),
            source_pubs=[
                ("swu_cqbys", now_utc - timedelta(days=1)),
                ("v2ex_jobs", now_utc - timedelta(days=2)),
            ],
            chunks=chunks,
            skills=["Python"],
        )
        s.commit()
        job_id = str(job.id)
        resume_id = str(resume.id)
        user_id = str(u.id)

    # 1. GET /api/jobs/{job_id}
    r_detail = client.get(f"/api/jobs/{job_id}")
    assert r_detail.status_code == 200
    ac_detail = r_detail.json()["apply_channels"]
    assert ac_detail["apply_urls"] == ["https://careers.example.com/apply?job=42"]
    assert "https://cdn.example.com/poster.PNG" not in ac_detail["apply_urls"]
    assert "https://cdn.example.com/style.css" not in ac_detail["apply_urls"]
    assert ac_detail["apply_emails"] == ["HR@Example.com", "campus.recruiting@swu.edu.cn"]
    assert len(ac_detail["source_urls"]) == 2

    # 2. GET /api/recommendations/{job_id}/evidence?resume_id=...
    r_ev = client.get(
        f"/api/recommendations/{job_id}/evidence",
        headers={"X-User-Id": user_id},
        params={"resume_id": resume_id},
    )
    assert r_ev.status_code == 200
    ac_ev = r_ev.json()["apply_channels"]
    assert ac_ev["apply_urls"] == ["https://careers.example.com/apply?job=42"]
    assert ac_ev["apply_emails"] == ["HR@Example.com", "campus.recruiting@swu.edu.cn"]
    assert len(ac_ev["source_urls"]) == 2


def test_company_interview_questions_co_creation_rewards_pii_and_detail_aggregation(
    patch_env: dict[str, Any],
) -> None:
    client: TestClient = patch_env["client"]
    # Touch imported community models to make sure metadata keeps them registered
    assert CompanyInterviewQuestion.__tablename__ == "company_interview_questions"

    # Initial demo profile has default credits=10
    init_credits = client.get("/api/profile").json()["credits"]
    assert init_credits == 10

    # 1. Valid submission with embedded phone, email, WeChat PII -> PII scrubbed, enters pending review (0 instant credits)
    r1 = client.post(
        "/api/companies/questions",
        json={
            "company_name": "星辰科技有限公司",
            "job_title": "后端开发实习生",
            "interview_round": "first",
            "question_type": "fundamentals",
            "question_text": "请解释 PostgreSQL MVCC 的可见性判断原理，面试官邮箱 hr_test@example.com 与手机 13800138000",
            "answer_hint": "结合 xmin/xmax 与事务快照分析，可加微信 wx_helper99 讨论",
        },
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["question"]["status"] == "pending"
    assert b1["credits_awarded"] == 0
    assert b1["remaining_daily_rewards"] == 3
    assert b1["current_credits"] == 10
    assert "管理员审核通过" in b1["message"]
    assert "hr_test@example.com" not in b1["question"]["question_text"]
    assert "13800138000" not in b1["question"]["question_text"]
    assert "[REDACTED]" in b1["question"]["question_text"]
    assert "wx_helper99" not in (b1["question"]["answer_hint"] or "")

    # 2. Duplicate question (same normalized company name + same question text with punctuation tweak) -> 409, no credits
    r_dup = client.post(
        "/api/companies/questions",
        json={
            "company_name": "星辰",
            "job_title": "后端开发实习生",
            "interview_round": "second",
            "question_type": "fundamentals",
            "question_text": "请解释 PostgreSQL MVCC 的可见性判断原理面试官邮箱 [REDACTED] 与手机 [REDACTED]",
        },
    )
    assert r_dup.status_code == 409
    assert client.get("/api/profile").json()["credits"] == 10

    # 3. Spam / repeated character gibberish (< 6 unique chars or < 15 chars) -> 422
    r_short = client.post(
        "/api/companies/questions",
        json={
            "company_name": "星辰科技",
            "job_title": "后端",
            "interview_round": "first",
            "question_type": "algorithm",
            "question_text": "太短的题目",
        },
    )
    assert r_short.status_code == 422

    r_gibberish = client.post(
        "/api/companies/questions",
        json={
            "company_name": "星辰科技",
            "job_title": "后端",
            "interview_round": "first",
            "question_type": "algorithm",
            "question_text": "aaaaaaaaaaaaaaaaaaaaaaabbb",
        },
    )
    assert r_gibberish.status_code == 422

    # 4. Submit 2nd, 3rd, and 4th valid questions -> all enter pending with 0 instant credits
    time.sleep(0.01)
    r2 = client.post(
        "/api/companies/questions",
        json={
            "company_name": "星辰科技",
            "job_title": "AI应用工程师",
            "interview_round": "second",
            "question_type": "system_design",
            "question_text": "如何设计一个结合 bm25s 与 pgvector RRF 的低内存混合检索流水线？",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["question"]["status"] == "pending"
    assert r2.json()["credits_awarded"] == 0
    assert r2.json()["current_credits"] == 10

    time.sleep(0.01)
    r3 = client.post(
        "/api/companies/questions",
        json={
            "company_name": "星辰科技",
            "job_title": "AI应用工程师",
            "interview_round": "third",
            "question_type": "project",
            "question_text": "请介绍你在 LangGraph 状态机中如何做有界分类自修正与防注入隔离？",
        },
    )
    assert r3.status_code == 200
    assert r3.json()["question"]["status"] == "pending"
    assert r3.json()["credits_awarded"] == 0
    assert r3.json()["current_credits"] == 10

    time.sleep(0.01)
    r4 = client.post(
        "/api/companies/questions",
        json={
            "company_name": "星辰科技",
            "job_title": "后端开发实习生",
            "interview_round": "hr",
            "question_type": "behavioral",
            "question_text": "当高并发压测出现内存尖峰时，你是如何定位问题并推动团队落地方案的？",
        },
    )
    assert r4.status_code == 200
    b4 = r4.json()
    assert b4["question"]["status"] == "pending"
    assert b4["credits_awarded"] == 0
    assert b4["current_credits"] == 10

    # 5. GET /api/companies/detail?name=... hides pending questions until admin approves
    detail_pending = client.get("/api/companies/detail", params={"name": "星辰科技"})
    assert detail_pending.status_code == 200
    assert detail_pending.json()["interview_question_count"] == 0
    assert detail_pending.json()["interview_questions"] == []


def test_product_feedback_submission_rate_limit_and_internal_review_idempotency(
    patch_env: dict[str, Any],
) -> None:
    client: TestClient = patch_env["client"]
    admin_secret: str = patch_env["admin_secret"]
    assert ProductFeedback.__tablename__ == "product_feedback"

    # Validation failures -> 422
    assert (
        client.post(
            "/api/support-feedback",
            json={"category": "bug_report", "details": "太短了"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/support-feedback",
            json={
                "category": "bug_report",
                "details": "这是一条满足长度要求的详细产品反馈描述文本。",
                "want_email_followup": True,
                "contact_email": "invalid-email-format",
            },
        ).status_code
        == 422
    )

    # Removed legacy category must be rejected on new submission (422)
    assert (
        client.post(
            "/api/support-feedback",
            json={
                "category": "ux_feedback",
                "details": "这是一条使用已废弃分类提交的足够长度反馈文本内容。",
            },
        ).status_code
        == 422
    )

    # 1. Submit 5 valid feedback items (daily limit = 5) using only the 3 allowed categories
    allowed_cats = ["feature_request", "bug_report", "other"]
    created_ids: list[str] = []
    for idx in range(5):
        time.sleep(0.01)
        resp = client.post(
            "/api/support-feedback",
            json={
                "category": allowed_cats[idx % 3],
                "details": f"建议在工作台第 {idx + 1} 栏增加一键筛选并保留滚动位置功能。",
                "want_email_followup": (idx == 0),
                "contact_email": "student@swu.edu.cn" if idx == 0 else None,
                "page_context": f"/jobs?page={idx + 1}",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "pending"
        assert body["credits_awarded"] == 0
        created_ids.append(body["id"])

    # 2. 6th submission on the same Shanghai day -> 429 Too Many Requests
    r_limit = client.post(
        "/api/support-feedback",
        json={
            "category": "other",
            "details": "第 6 条合法长度的产品反馈应该被单日限流拦截。",
        },
    )
    assert r_limit.status_code == 429

    # 3. Wrong or missing X-Admin-Secret on internal review -> 401
    target_id = created_ids[0]
    assert (
        client.post(
            f"/internal/support-feedback/{target_id}/review",
            json={"decision": "adopted"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            f"/internal/support-feedback/{target_id}/review",
            headers={"X-Admin-Secret": "wrong-secret"},
            json={"decision": "adopted"},
        ).status_code
        == 401
    )

    # 4. Valid internal review -> adopted (+5 credits atomically)
    init_credits = client.get("/api/profile").json()["credits"]
    r_adopt = client.post(
        f"/internal/support-feedback/{target_id}/review",
        headers={"X-Admin-Secret": admin_secret},
        json={
            "decision": "adopted",
            "admin_note": "好建议，已在 Phase 4D 采纳排期！",
        },
    )
    assert r_adopt.status_code == 200
    adopt_body = r_adopt.json()
    assert adopt_body["status"] == "adopted"
    assert adopt_body["credits_awarded"] == 5
    assert adopt_body["current_credits"] == init_credits + 5
    assert adopt_body["reviewed_at"] is not None
    assert adopt_body["admin_note"] == "好建议，已在 Phase 4D 采纳排期！"

    # 5. Second review call on already-reviewed feedback -> 409 Conflict & NO double credits
    r_second = client.post(
        f"/internal/support-feedback/{target_id}/review",
        headers={"X-Admin-Secret": admin_secret},
        json={"decision": "adopted", "credits_to_award": 10},
    )
    assert r_second.status_code == 409
    assert client.get("/api/profile").json()["credits"] == init_credits + 5

    # 6. Non-adopted decision forces credits_awarded=0 even if credits_to_award was passed
    second_id = created_ids[1]
    r_res = client.post(
        f"/internal/support-feedback/{second_id}/review",
        headers={"X-Admin-Secret": admin_secret},
        json={"decision": "resolved", "credits_to_award": 20, "admin_note": "已修复"},
    )
    assert r_res.status_code == 200
    assert r_res.json()["credits_awarded"] == 0
    assert r_res.json()["current_credits"] == init_credits + 5

    # 7. GET /api/support-feedback/mine returns all 5 ordered newest-first with updated statuses
    mine = client.get("/api/support-feedback/mine")
    assert mine.status_code == 200
    mine_body = mine.json()
    assert mine_body["total"] == 5
    assert [it["id"] for it in mine_body["items"]] == list(reversed(created_ids))
    adopted_entry = next(it for it in mine_body["items"] if it["id"] == target_id)
    assert adopted_entry["status"] == "adopted"
    assert adopted_entry["credits_awarded"] == 5
    assert adopted_entry["admin_note"] == "好建议，已在 Phase 4D 采纳排期！"
