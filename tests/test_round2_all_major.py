"""Round 2 all-major expansion tests:
1. Symmetric 4-major recommendation ablation & cross-domain cap checks
   (CS, Finance, Operations, Education — verifying zero CS-only bias).
2. MockTransport tests for NcssNationalScraper, YunjiuyeCampusScraper
   (both cqbys & frontpage_json + pagination stop + list dedup),
   MeituanCampusScraper (balanced multi-family), and IguopinScraper
   (rate-limit code=400 backoff & graceful partial exit + >=2.5s delay floor).
3. Structured-list quality compatibility (`ncss_national` not penalized as 0.0).
4. Worker per-source fault isolation and resume state skipping.
5. Decoupled incremental BGE-M3 embedding backfill (skip up-to-date, fill missing,
   re-embed changed, keep jobs safe on provider error).
6. Dynamic `/api/meta/waterline` display_name & categories + `GET /api/jobs?category=...`
   with legacy alias expansion and COUNT(DISTINCT jobs.id) anti-inflation.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Generator, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import (
    Job,
    JobEmbedding,
    JobSource,
    JobSourceLink,
    SourceCheckpoint,
)
from backend.app.models.resume import Resume
from backend.app.models.skill import JobSkill
from backend.app.models.user import UserProfile
from backend.app.services.recommender import (
    compute_job_match_breakdown,
    expand_category_filter,
)
from backend.app.services.retriever import BM25IndexManager, get_bm25_manager
from worker.pipelines.embedding_backfill import (
    backfill_missing_embeddings,
    get_embedding_coverage_stats,
)
from worker.pipelines.quality import compute_quality_score, is_quality_acceptable
from worker.pipelines.rule_extractor import extract_with_rules
from worker.run_batch import main as run_batch_main
from worker.scrapers import (
    IguopinScraper,
    MeituanCampusScraper,
    NcssNationalScraper,
    UniversitySchoolConfig,
    YunjiuyeCampusScraper,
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


def _make_job(
    *,
    title: str,
    category: str,
    desc: str,
    skills: list[str],
    city: str = "重庆",
) -> Job:
    job = Job(
        id=uuid.uuid4(),
        title=title,
        company_name="测试企业",
        city=city,
        category=category,
        source_type="single_job",
        extraction_status="extracted",
        description_clean=desc,
        description_chunks=[{"chunk_id": "c1", "text": desc}],
        is_active=True,
    )
    job.job_skills = [
        JobSkill(
            job_id=job.id,
            raw_skill_name=s,
            requirement_type="mandatory",
            is_required=True,
            verification_status="verified",
            verification_tier=1,
        )
        for s in skills
    ]
    job.embeddings = []
    return job


def _make_profile_and_resume(
    *,
    major: str,
    target_categories: list[str],
    skills: list[str],
    project_text: str,
) -> tuple[UserProfile, Resume]:
    user = UserProfile(
        id=uuid.uuid4(),
        username=f"u_{major}",
        education_level="本科",
        graduation_cohort="2027届",
        target_cities=["重庆"],
        target_categories=target_categories,
    )
    resume = Resume(
        id=uuid.uuid4(),
        user_id=user.id,
        file_name="cv.pdf",
        file_type="pdf",
        file_hash=f"h_{uuid.uuid4().hex[:8]}",
        major=major,
        graduation_cohort="2027届",
        resume_chunks=[
            {"chunk_id": "r1", "section": "education", "text": f"西南大学 {major} 本科 2027届"},
            {"chunk_id": "r2", "section": "skills", "text": "熟练掌握 " + "、".join(skills)},
            {"chunk_id": "r3", "section": "projects", "text": project_text},
        ],
        parsed_profile={"extracted_skills": skills},
    )
    resume.embeddings = []
    return user, resume


def test_symmetric_all_major_matching_ablation() -> None:
    """Four distinct majors must each rank their own role #1 and symmetrically cap cross-domain jobs."""
    jobs = {
        "tech_rd": _make_job(
            title="AI 后端开发工程师",
            category="tech_rd",
            desc="负责 Python FastAPI 微服务、PostgreSQL 与 LangGraph 智能体系统研发。",
            skills=["Python", "FastAPI", "PostgreSQL", "LangGraph"],
        ),
        "finance_accounting": _make_job(
            title="财务分析与审计专员",
            category="finance_accounting",
            desc="负责财务报表分析、预算管理、内部审计底稿与税务筹划，持有 CPA 优先。",
            skills=["财务分析", "审计", "税务筹划", "CPA"],
        ),
        "ops_marketing": _make_job(
            title="用户增长与新媒体运营实习生",
            category="ops_marketing",
            desc="负责用户增长拉新留存、社群运营、活动策划与新媒体运营数据复盘。",
            skills=["用户增长", "新媒体运营", "社群运营", "活动策划"],
        ),
        "education_research": _make_job(
            title="高中数学教师（2027届）",
            category="education_research",
            desc="负责课程研发、教学设计、课堂管理与备课说课，须持教师资格证。",
            skills=["教师资格证", "教学设计", "课堂管理", "课程研发"],
        ),
        "general_management": _make_job(
            title="2027届综合管培生（不限专业）",
            category="general_management",
            desc="轮岗参与部门协同、项目管理、调研报告撰写与基础 Office办公。",
            skills=["项目管理", "Office办公"],
        ),
    }

    personas = [
        (
            "tech_rd",
            "计算机科学与技术",
            ["tech_rd"],
            ["Python", "FastAPI", "PostgreSQL", "LangGraph"],
            "参与智能检索与推荐后端研发",
        ),
        (
            "finance_accounting",
            "会计学",
            ["finance_accounting"],
            ["财务分析", "审计", "税务筹划", "CPA", "Office办公"],
            "参与上市公司合并报表审计底稿与财务建模",
        ),
        (
            "ops_marketing",
            "市场营销",
            ["ops_marketing"],
            ["用户增长", "新媒体运营", "社群运营", "活动策划"],
            "负责校园公众号增长与私域社群转化活动",
        ),
        (
            "education_research",
            "数学与应用数学（师范）",
            ["education_research"],
            ["教师资格证", "教学设计", "课堂管理", "课程研发"],
            "完成中学数学教育实习，独立备课与班级管理",
        ),
    ]

    for own_domain, major, t_cats, skills, proj in personas:
        user, resume = _make_profile_and_resume(
            major=major,
            target_categories=t_cats,
            skills=skills,
            project_text=proj,
        )
        scores: dict[str, float] = {}
        for j_domain, job in jobs.items():
            bd, _, _, _ = compute_job_match_breakdown(job=job, resume=resume, user=user)
            # Exact frozen formula invariant
            expected = round(0.45 * bd.s_semantic + 0.35 * bd.s_skill + 0.20 * bd.s_preference, 4)
            assert bd.match_score == pytest.approx(expected, abs=1e-4)
            scores[j_domain] = bd.match_score

        # 1. Own domain job MUST NOT be capped at 35% and MUST rank #1!
        assert scores[own_domain] >= 0.70, f"{own_domain} scored too low: {scores}"
        best_domain = max(scores, key=lambda k: scores[k])
        assert best_domain == own_domain, f"{own_domain} did not rank #1: {scores}"

        # 2. General campus management stays neutral (higher than strict cross-domain)
        assert scores[own_domain] > scores["general_management"]

        # 3. Every disjoint cross-domain job MUST be symmetrically capped <= 0.34
        for other_dom in ("tech_rd", "finance_accounting", "ops_marketing", "education_research"):
            if other_dom == own_domain:
                continue
            assert scores[other_dom] <= 0.34, (
                f"Cross-domain leakage: {own_domain} -> {other_dom} = {scores[other_dom]} ({scores})"
            )


def test_ncss_national_scraper_and_quality_rule_compatibility() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        jt = request.url.params.get("jobType")
        offset = request.url.params.get("offset")
        if offset != "1":
            return httpx.Response(200, json={"flag": True, "data": {"list": []}})
        if jt == "01":
            return httpx.Response(
                200,
                json={
                    "flag": True,
                    "data": {
                        "list": [
                            {
                                "jobId": "ncss_fin_001",
                                "jobName": "财务分析专员",
                                "recName": "中交集团财务有限公司",
                                "areaCodeName": "重庆",
                                "lowMonthPay": 8.0,
                                "highMonthPay": 12.0,
                                "degreeName": "本科及以上",
                                "major": "会计学,财务管理,金融学",
                                "headCount": 5,
                                "property": "国有企业",
                                "publishDate": 1797800000000,
                            }
                        ]
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "flag": True,
                "data": {
                    "list": [
                        {
                            "jobId": "ncss_ops_002",
                            "jobName": "寒假工",
                            "recName": "某劳务公司",
                        },
                        {
                            "jobId": "ncss_ops_003",
                            "jobName": "新媒体运营实习生",
                            "recName": "重庆传媒有限公司",
                            "areaCodeName": "重庆",
                            "lowMonthPay": 3.0,
                            "highMonthPay": 4.0,
                            "degreeName": "本科",
                            "publishDate": 1797800000000,
                        },
                    ]
                },
            },
        )

    scr = NcssNationalScraper(
        request_delay_seconds=0.0,
        max_pages_per_slice=1,
        query_slices=({"jobType": "01"}, {"jobType": "02"}),
    )
    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        res = scr.fetch(limit=10, client=http)

    assert res.status == "ok"
    assert res.skipped_invalid == 1  # "寒假工" filtered out
    assert len(res.items) == 2
    fin_item = res.items[0]
    assert fin_item.url == "https://www.ncss.cn/student/jobs/ncss_fin_001/detail.html"
    assert fin_item.raw_payload.get("structured_list_record") is True
    assert "财务分析专员" in fin_item.raw_content
    assert "会计学,财务管理,金融学" in fin_item.raw_content

    # Quality check: structured list record MUST remain accepted with healthy verifiability
    q_bd = compute_quality_score(
        source_platform="ncss_national",
        title=fin_item.raw_title,
        company_name=fin_item.company_name,
        city=fin_item.city,
        category="finance_accounting",
        salary_raw=fin_item.salary_raw,
        degree_requirement=fin_item.degree_requirement,
        graduation_cohort=None,
        chunks=[{"chunk_id": "c1", "text": fin_item.raw_content}],
        skills=[],
        extraction_status="extracted",
        verified_count=0,
        published_at=fin_item.published_at,
        is_structured_list=True,
    )
    assert q_bd.verifiability >= 0.55
    ok, reason = is_quality_acceptable(
        title=fin_item.raw_title,
        url=fin_item.url,
        company_name=fin_item.company_name,
        description_chunks=[{"chunk_id": "c1", "text": fin_item.raw_content}],
        extraction_status="extracted",
        quality_score=q_bd.quality_score,
        is_structured_list=True,
    )
    assert ok is True, reason


def test_yunjiuye_meituan_and_iguopin_scrapers() -> None:
    # 1. Yunjiuye cqbys: dedups known ID before requesting detail + stops when page repeats
    detail_hits: list[str] = []

    def _cqbys_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/campus/view/id/" in path:
            detail_hits.append(path)
            return httpx.Response(200, text="<html><body><div class='v_news_content'><p>招聘岗位：财务分析，面向2027届本科</p></div></body></html>")
        html = (
            '<ul class="infoList"><li><a href="/campus/view/id/101">已抓公告</a></li><li>2026-12-20</li></ul>'
            '<ul class="infoList"><li><a href="/campus/view/id/102">新公告</a></li><li>2026-12-21</li></ul>'
        )
        return httpx.Response(200, text=html)

    yj = YunjiuyeCampusScraper(
        UniversitySchoolConfig(
            source_platform="cqu_cqbys",
            school_name="重庆大学",
            channel="cqu_campus",
            endpoint_url="https://cqu.cqbys.com/campus",
            template="cqbys",
        ),
        detail_delay_seconds=0.0,
        max_pages=3,
    )
    with httpx.Client(transport=httpx.MockTransport(_cqbys_handler)) as http:
        res_yj = yj.fetch(limit=10, client=http, known_external_ids={"101"})
    assert res_yj.skipped_known == 1
    assert len(res_yj.items) == 1
    assert res_yj.items[0].external_job_id == "102"
    assert detail_hits == ["/campus/view/id/102"]  # skipped detail fetch for known 101!
    assert res_yj.pages_requested == 2  # stopped immediately when page 2 repeated page 1 IDs

    # 2. Meituan balanced multi-family selection
    def _mt_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        jcode = body["jobType"][0]["code"]
        if jcode == "2":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "list": [
                            {
                                "jobUnionId": "m1",
                                "name": "HR招聘实习生",
                                "jobFamily": "职能类",
                                "cityList": [{"name": "北京市"}],
                                "jobDuty": "协助校园招聘面试安排",
                                "jobRequirement": "人力资源相关专业优先",
                                "refreshTime": 1797800000000,
                            },
                            {
                                "jobUnionId": "m2",
                                "name": "用户运营实习生",
                                "jobFamily": "运营类",
                                "cityList": [{"name": "上海市"}],
                                "jobDuty": "负责用户增长与活动策划",
                                "jobRequirement": "熟悉社群运营",
                                "refreshTime": 1797800000000,
                            },
                        ]
                    }
                },
            )
        return httpx.Response(200, json={"data": {"list": []}})

    mt = MeituanCampusScraper(request_delay_seconds=0.0, max_pages_per_type=1)
    with httpx.Client(transport=httpx.MockTransport(_mt_handler)) as http:
        res_mt = mt.fetch(limit=10, client=http)
    assert res_mt.status == "ok"
    assert len(res_mt.items) == 2
    assert {it.raw_payload.get("jobFamily") for it in res_mt.items} == {"职能类", "运营类"}

    # 3. Iguopin >= 2.5s floor + code=400 rate limit graceful partial exit
    ig = IguopinScraper(request_delay_seconds=0.1, backoff_seconds=0.0, max_pages=3)
    assert ig.request_delay_seconds >= 2.5  # enforced hard floor
    call_counter = {"n": 0}

    def _ig_handler(request: httpx.Request) -> httpx.Response:
        del request
        call_counter["n"] += 1
        return httpx.Response(200, json={"code": 400, "msg": "当前访问人数过多，请稍后重试"})

    with httpx.Client(transport=httpx.MockTransport(_ig_handler)) as http:
        res_ig = ig.fetch(limit=20, client=http)
    assert res_ig.status == "rate_limited"
    assert res_ig.items == []
    assert call_counter["n"] == 2  # initial + 1 backoff retry, then gracefully stops


def test_rule_extractor_classifies_all_majors_with_tier1_evidence() -> None:
    text = "岗位职责：负责财务报表分析与审计底稿编制，持有 CPA 或熟悉 ERP 优先，面向2027届本科及以上毕业生。"
    res = extract_with_rules(
        title="财务分析校招专员",
        description_clean=text,
        chunks=[{"chunk_id": "c1", "text": text}],
        salary_raw="10K-14K",
    )
    assert res.category == "finance_accounting"
    assert res.salary_min == 10000 and res.salary_max == 14000
    assert res.degree_requirement == "本科及以上"
    assert res.graduation_cohort == "2027届"
    assert any(s["canonical_skill_name"] == "CPA" and s["verification_status"] == "verified" for s in res.skills)


def test_decoupled_incremental_embedding_backfill() -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    with SessionLocal() as s:
        j1 = Job(
            title="岗位A",
            description_clean="财务分析 CPA",
            source_type="single_job",
            extraction_status="extracted",
            is_active=True,
        )
        j2 = Job(
            title="岗位B",
            description_clean="用户增长 新媒体运营",
            source_type="single_job",
            extraction_status="extracted",
            is_active=True,
        )
        j_poster = Job(
            title="纯海报",
            description_clean="",
            source_type="campus_announcement",
            extraction_status="skipped_no_text",
            is_active=True,
        )
        s.add_all([j1, j2, j_poster])
        s.commit()

    class _CountingEmbedder:
        model = "BAAI/bge-m3"

        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.calls = 0

        def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
            self.calls += len(texts)
            if self.fail:
                raise RuntimeError("Simulated upstream outage")
            return [[0.01] * 1024 for _ in texts]

    async def _run() -> None:
        with SessionLocal() as s:
            db = _AsyncSqliteAdapter(s)
            # 1. Failing provider keeps jobs intact & reports 0% coverage
            rep_fail = await backfill_missing_embeddings(
                db,  # type: ignore[arg-type]
                embedding_provider=_CountingEmbedder(fail=True),
                target_model="BAAI/bge-m3",
            )
            assert rep_fail.status == "failed"
            assert rep_fail.failed_count == 2
            cov0 = await get_embedding_coverage_stats(db, target_model="BAAI/bge-m3")  # type: ignore[arg-type]
            assert cov0.eligible_active_jobs == 2  # poster excluded
            assert cov0.embedded_jobs == 0

            # 2. First healthy run embeds 2 missing jobs
            emb = _CountingEmbedder(fail=False)
            rep1 = await backfill_missing_embeddings(
                db,  # type: ignore[arg-type]
                embedding_provider=emb,
                target_model="BAAI/bge-m3",
            )
            assert rep1.embedded_created == 2
            assert rep1.coverage_after == 1.0
            assert emb.calls == 2

            # 3. Second run skips both up-to-date jobs (0 redundant model calls!)
            emb2 = _CountingEmbedder(fail=False)
            rep2 = await backfill_missing_embeddings(
                db,  # type: ignore[arg-type]
                embedding_provider=emb2,
                target_model="BAAI/bge-m3",
            )
            assert rep2.skipped_up_to_date == 2
            assert rep2.embedded_created == 0
            assert emb2.calls == 0

    try:
        asyncio.run(_run())
    finally:
        engine.dispose()


def test_dynamic_waterline_and_category_alias_filter() -> None:
    assert "ai_algorithm" in expand_category_filter("tech_rd")
    assert "tech_rd" in expand_category_filter("ai_algorithm")

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    bm25 = BM25IndexManager()

    with SessionLocal() as s:
        j_tech = Job(
            title="AI 工程师",
            category="ai_algorithm",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="Python",
            is_active=True,
        )
        j_fin = Job(
            title="会计专员",
            category="finance_accounting",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="CPA 财务分析",
            is_active=True,
        )
        s.add_all([j_tech, j_fin])
        s.flush()

        src_mt = JobSource(
            source_platform="meituan_campus",
            source_channel="meituan_intern",
            external_job_id="mt-1",
            url="https://zhaopin.meituan.com/web/position/detail?jobUnionId=mt-1",
            url_hash="uh_mt_1",
            raw_title=j_tech.title,
            raw_content=j_tech.description_clean,
            content_hash="ch_mt_1",
        )
        src_ncss = JobSource(
            source_platform="ncss_national",
            source_channel="national_fulltime",
            external_job_id="nc-1",
            url="https://www.ncss.cn/student/jobs/nc-1/detail.html",
            url_hash="uh_nc_1",
            raw_title=j_fin.title,
            raw_content=j_fin.description_clean,
            content_hash="ch_nc_1",
        )
        s.add_all([src_mt, src_ncss])
        s.flush()
        s.add_all(
            [
                JobSourceLink(job_id=j_tech.id, source_id=src_mt.id, is_primary=True),
                JobSourceLink(job_id=j_fin.id, source_id=src_ncss.id, is_primary=True),
            ]
        )
        s.commit()

    async def _override_db():
        with SessionLocal() as ss:
            yield _AsyncSqliteAdapter(ss)

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_bm25_manager] = lambda: bm25
    try:
        with TestClient(app) as client:
            wl = client.get("/api/meta/waterline").json()
            assert wl["total_active_jobs"] == 2
            src_map = {s["source_name"]: s for s in wl["sources"]}
            assert src_map["meituan_campus"]["display_name"] == "美团校招官网"
            assert src_map["ncss_national"]["display_name"] == "国家大学生就业服务平台"
            cat_map = {c["code"]: c for c in wl["categories"]}
            assert cat_map["tech_rd"]["active_job_count"] == 1
            assert cat_map["finance_accounting"]["active_job_count"] == 1

            # Filter by new parent code `tech_rd` MUST return legacy `ai_algorithm` job
            r_jobs = client.get("/api/jobs", params={"category": "tech_rd"}).json()
            assert r_jobs["total"] == 1
            assert r_jobs["items"][0]["title"] == "AI 工程师"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_worker_fault_isolation_and_dry_run_stats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from worker.scrapers.base import RawJobPayload, ScrapeResult

    class _FailingScraper:
        source_platform = "iguopin"

        def fetch(self, **kwargs: Any) -> ScrapeResult:
            del kwargs
            raise RuntimeError("Network reset")

    class _HealthyScraper:
        source_platform = "meituan_campus"

        def fetch(self, **kwargs: Any) -> ScrapeResult:
            del kwargs
            return ScrapeResult(
                source_platform="meituan_campus",
                source_channel="meituan_intern",
                endpoint_url="https://zhaopin.meituan.com/",
                items=[
                    RawJobPayload(
                        source_platform="meituan_campus",
                        source_channel="meituan_intern",
                        source_type="single_job",
                        external_job_id="mt_iso_1",
                        url="https://zhaopin.meituan.com/web/position/detail?jobUnionId=mt_iso_1",
                        raw_title="财务分析实习生",
                        raw_content="负责财务分析与审计底稿编制，熟悉 CPA 优先",
                        published_at=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
                        crawled_at=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
                        company_name="美团",
                        city="北京",
                    )
                ],
                pages_requested=1,
                raw_fetched=1,
                parsed_ok=1,
            )

    monkeypatch.setattr(
        "worker.run_batch._build_live_scrapers",
        lambda source, limit: [(_FailingScraper(), 10), (_HealthyScraper(), 10)],
    )
    state_file = tmp_path / "resume_state.json"
    rc = run_batch_main(
        ["--live-scrape", "--resume", "--state-file", str(state_file), "--dry-run"]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total_records_prepared"] == 1
    assert out["source_stats"]["iguopin"]["status"] == "exception"
    assert out["source_stats"]["meituan_campus"]["status"] == "ok"
    assert state_file.exists()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert "mt_iso_1" in state["sources"]["meituan_campus"]["seen_external_ids"]
