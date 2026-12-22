"""Offline regression tests for Phase 5G:
1. Job matching score calibration (CS/AI Agent resume vs AI Infra, Tech Lead, Overseas Growth/Marketing, Volunteer Teaching).
2. Resume section segmentation (header stripping, awards/skills/campus boundary truncation, expanded skill taxonomy, one-click re-parse).
3. Dynamic alias-aware JD evidence span anchoring (e.g., C++ <-> CPP, LLM <-> 大模型).
"""

from __future__ import annotations

import io
import uuid
from collections.abc import Generator
from datetime import datetime, timezone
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
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import Job
from backend.app.models.resume import Resume
from backend.app.services.pii_sanitizer import (
    build_outbound_resume_text,
    extract_resume_skills,
)
from backend.app.services.resume_parser import parse_resume_bytes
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


def _make_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture()
def env5g() -> Generator[dict[str, Any], None, None]:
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

    bm25_mgr = BM25IndexManager()
    fake_sender = FakeEmailSender()
    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_bm25_manager] = lambda: bm25_mgr
    app.dependency_overrides[get_reranker_provider] = lambda: None
    app.dependency_overrides[get_resume_embedding_provider] = lambda: None
    app.dependency_overrides[get_email_sender] = lambda: fake_sender

    now = datetime.now(timezone.utc)
    with SessionLocal() as s:
        job_ai = Job(
            id=uuid.uuid4(),
            title="AI Agent 与大模型应用开发工程师",
            company_name="星辰智能",
            city="重庆",
            category="ai_algorithm",
            source_type="single_job",
            extraction_status="extracted",
            description_clean=(
                "## 一、岗位职责\n"
                "负责大模型智能体编排、RAG 检索增强与 Text-to-SQL 数据问答研发。\n"
                "## 二、任职要求\n"
                "熟练掌握 Python、FastAPI、LangGraph、PostgreSQL 与 Docker，熟悉 CPP 或 Go 优先。"
            ),
            description_chunks=[
                {
                    "chunk_id": "c1",
                    "text": "## 一、岗位职责\n负责大模型智能体编排、RAG 检索增强与 Text-to-SQL 数据问答研发。",
                },
                {
                    "chunk_id": "c2",
                    "text": "## 二、任职要求\n熟练掌握 Python、FastAPI、LangGraph、PostgreSQL 与 Docker，熟悉 CPP 或 Golang 优先。",
                },
            ],
            published_at=now,
            is_active=True,
        )
        job_tech_lead = Job(
            id=uuid.uuid4(),
            title="[招聘]技术负责人",
            company_name="极客云创",
            city="深圳",
            category=None,
            source_type="single_job",
            extraction_status="extracted",
            description_clean=(
                "负责核心后端架构演进与工程团队日常研发管理，"
                "技术栈涉及 Python、Go、PostgreSQL、Docker、Kubernetes 与 Linux 微服务体系。"
            ),
            description_chunks=[
                {
                    "chunk_id": "c1",
                    "text": "负责核心后端架构演进与工程团队日常研发管理，技术栈涉及 Python、Go、PostgreSQL、Docker、Kubernetes 与 Linux 微服务体系。",
                }
            ],
            published_at=now,
            is_active=True,
        )
        job_marketing = Job(
            id=uuid.uuid4(),
            title="海外用户增长/市场运营负责人",
            company_name="出海互动娱乐",
            city="广州",
            category=None,
            source_type="single_job",
            extraction_status="pending",
            description_clean=(
                "负责海外社交媒体渠道投放、KOL 商务拓展、品牌活动策划与社群日常增长运营，"
                "具备优秀的跨团队沟通能力与海外市场敏锐度。"
            ),
            description_chunks=None,
            published_at=now,
            is_active=True,
        )
        job_teaching = Job(
            id=uuid.uuid4(),
            title="美丽中国支教项目2027级项目老师",
            company_name=None,
            city=None,
            category=None,
            source_type="campus_announcement",
            extraction_status="pending",
            description_clean=(
                "选拔优秀应届高校毕业生前往乡村中小学开展为期两年的课堂教学与育人实践工作，"
                "热爱教育公益事业，具备良好的沟通协作能力、学习能力与责任心。"
            ),
            description_chunks=None,
            published_at=now,
            is_active=True,
        )
        s.add_all([job_ai, job_tech_lead, job_marketing, job_teaching])
        s.commit()

        ids = {
            "ai": str(job_ai.id),
            "tech_lead": str(job_tech_lead.id),
            "marketing": str(job_marketing.id),
            "teaching": str(job_teaching.id),
        }

    with TestClient(app) as client:
        reg = register_verified_user(
            client,
            fake_sender,
            "phase5g_cs@qq.com",
            "Password123!",
            nickname="CSAgent",
        )
        assert reg.status_code == 200, reg.text
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        client.patch(
            "/api/profile",
            headers=headers,
            json={
                "education_level": "本科",
                "graduation_cohort": "2027",
                "target_cities": ["重庆", "成都"],
                "target_categories": ["AI 应用开发", "后端研发"],
            },
        )
        yield {
            "client": client,
            "headers": headers,
            "session_factory": SessionLocal,
            "job_ids": ids,
            "user_id": uuid.UUID(reg.json()["user"]["id"]),
        }

    app.dependency_overrides.clear()
    engine.dispose()


def test_resume_section_segmentation_skill_extraction_and_reparse(
    env5g: dict[str, Any],
) -> None:
    sample_lines = [
        "王明轩 | 求职意向：AI Agent 研发实习生",
        "13812345678 | wangmx_test@swu.edu.cn | https://github.com/wangmx-ai",
        "一、教育背景 / Education",
        "西南大学 计算机科学与技术 本科（2023.09 - 2027.06） GPA 3.8/4.0",
        "二、项目经历 / Projects",
        "JobPilot 智能求职助手：基于 FastAPI、LangGraph、RAG 与 PostgreSQL 构建混合检索与证据核验系统",
        "企业级数据洞察平台：基于 MCP、Text-to-SQL 与 DuckDB 实现本地自然语言数据分析管道",
        "三、荣誉奖项",
        "全国大学生计算机设计大赛国家二等奖（2025）",
        "校级一等学业奖学金",
        "【证书与技能】",
        "熟练掌握 Python、C++、Git、Docker、MySQL；熟悉 PyTorch、Transformers、Scikit-learn、Pandas 与 YOLOv8 视觉模型训练；CET-6",
        "▎校园实践",
        "计算机学院学生科技协会技术部部长，组织校内开源技术沙龙",
        "实习经历",
        "某科技公司 AI 研发实习生：参与大模型检索评测与数据清洗流水线开发",
    ]
    docx_bytes = _make_docx_bytes(sample_lines)
    parsed = parse_resume_bytes(file_name="agent_cv.docx", file_bytes=docx_bytes)

    # 1. `专业技能` (证书与技能) MUST be populated, NOT empty
    assert len(parsed.sections["skills"]) >= 1
    assert any("Transformers" in ln for ln in parsed.sections["skills"])

    # 2. `荣誉奖项` and `校园实践` MUST be isolated and MUST NOT pollute `项目经历`
    assert len(parsed.sections["awards"]) == 2
    assert len(parsed.sections["campus"]) == 1
    assert len(parsed.sections["internships"]) == 1
    projects_joined = "\n".join(parsed.sections["projects"])
    assert "计算机设计大赛" not in projects_joined
    assert "奖学金" not in projects_joined
    assert "证书与技能" not in projects_joined
    assert "Transformers" not in projects_joined
    assert "学生科技协会" not in projects_joined

    # 3. Top personal header (name, phone, email, GitHub, job intention) MUST NOT pollute `项目经历`
    assert "王明轩" not in projects_joined
    assert "13812345678" not in projects_joined
    assert "github.com/wangmx-ai" not in projects_joined
    assert len(parsed.sections["header"]) == 2

    # 4. Outbound text excludes `header` and extracts expanded AI/data/engineering skills
    outbound = build_outbound_resume_text(parsed.chunks_as_dicts())
    assert "王明轩" not in outbound
    assert "13812345678" not in outbound
    extracted = set(extract_resume_skills(outbound))
    for expected_sk in (
        "Python",
        "C++",
        "FastAPI",
        "LangGraph",
        "RAG",
        "MCP",
        "Text-to-SQL",
        "DuckDB",
        "Git",
        "Transformers",
        "Scikit-learn",
        "Pandas",
        "MySQL",
        "YOLOv8",
    ):
        assert expected_sk in extracted, f"Missing expected skill {expected_sk} in {extracted}"

    # 5. Verify one-click `POST /api/resumes/{id}/reparse` repairs an old polluted DB resume
    client: TestClient = env5g["client"]
    headers: dict[str, str] = env5g["headers"]
    SessionLocal = env5g["session_factory"]
    user_id: uuid.UUID = env5g["user_id"]

    with SessionLocal() as s:
        polluted_resume = Resume(
            id=uuid.uuid4(),
            user_id=user_id,
            file_name="legacy_polluted.docx",
            file_type="docx",
            file_hash="f" * 64,
            version_label="旧版错乱简历",
            is_active=True,
            # Simulate old parser bug: header in `summary`, and awards/skills/campus all stuck in `projects`
            resume_chunks=[
                {"chunk_id": "r1", "section": "summary", "text": "王明轩 | 求职意向：AI 研发"},
                {"chunk_id": "r2", "section": "education", "text": "西南大学 计算机科学与技术 本科"},
                {"chunk_id": "r3", "section": "projects", "text": "基于 LangGraph 与 RAG 构建智能问答"},
                {"chunk_id": "r4", "section": "projects", "text": "荣誉奖项"},
                {"chunk_id": "r5", "section": "projects", "text": "数学建模竞赛一等奖"},
                {"chunk_id": "r6", "section": "projects", "text": "证书与技能"},
                {"chunk_id": "r7", "section": "projects", "text": "熟悉 Python、DuckDB、MCP、Text-to-SQL、Pandas、Git"},
                {"chunk_id": "r8", "section": "projects", "text": "校园实践"},
                {"chunk_id": "r9", "section": "projects", "text": "开源社团负责人"},
            ],
            parsed_profile={"sections": {}, "extracted_skills": ["Python"]},
        )
        s.add(polluted_resume)
        s.commit()
        polluted_id = str(polluted_resume.id)

    rep = client.post(f"/api/resumes/{polluted_id}/reparse", headers=headers)
    assert rep.status_code == 200, rep.text
    rep_data = rep.json()
    rep_sections = rep_data["parsed_profile"]["sections"]
    assert any("DuckDB" in s for s in rep_sections["skills"])
    assert any("数学建模" in s for s in rep_sections["awards"])
    assert any("开源社团" in s for s in rep_sections["campus"])
    assert all("数学建模" not in s and "DuckDB" not in s for s in rep_sections["projects"])
    for sk in ("RAG", "DuckDB", "MCP", "Text-to-SQL", "Pandas", "Git"):
        assert sk in rep_data["parsed_profile"]["extracted_skills"]


def test_cs_agent_matching_calibration_and_evidence_alias_highlights(
    env5g: dict[str, Any],
) -> None:
    client: TestClient = env5g["client"]
    headers: dict[str, str] = env5g["headers"]
    job_ids: dict[str, str] = env5g["job_ids"]

    cv_bytes = _make_docx_bytes(
        [
            "陈同学 | 13900001111 | chen@swu.edu.cn",
            "教育背景",
            "西南大学 软件工程 本科 2027届",
            "证书与技能",
            "熟悉 Python、C++、FastAPI、PostgreSQL、Docker、Git、LangGraph、RAG、Text-to-SQL、PyTorch",
            "项目经历",
            "多智能体代码与岗位检索系统：负责大模型 Agent 状态机、混合检索与后端接口研发",
        ]
    )
    up = client.post(
        "/api/resumes/upload",
        headers=headers,
        files={
            "file": (
                "cs_agent.docx",
                cv_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert up.status_code == 200, up.text
    resume_id = up.json()["id"]

    rec = client.post(
        "/api/recommendations",
        headers=headers,
        json={"resume_id": resume_id, "top_k": 10},
    )
    assert rec.status_code == 200, rec.text
    items = {
        it["job_id"]: it
        for it in (rec.json()["primary_items"] + rec.json()["gated_out_items"])
    }

    s_ai = items[job_ids["ai"]]["match_score"]
    s_tech_lead = items[job_ids["tech_lead"]]["match_score"]
    s_marketing = items[job_ids["marketing"]]["match_score"]
    s_teaching = items[job_ids["teaching"]]["match_score"]

    # 1. Non-tech volunteer teaching & pure marketing/ops MUST be capped strictly < 0.40 (in [0.15, 0.38])
    assert 0.15 <= s_teaching <= 0.38, f"Expected volunteer teaching in [0.15, 0.38], got {s_teaching}"
    assert 0.15 <= s_marketing <= 0.38, f"Expected marketing/ops in [0.15, 0.38], got {s_marketing}"

    # 2. Genuine tech/AI jobs MUST score significantly higher and rank above non-tech roles
    assert 0.65 <= s_ai <= 0.96, f"Expected AI Agent role in [0.65, 0.96], got {s_ai}"
    assert s_ai > s_tech_lead > s_marketing
    assert s_tech_lead > s_teaching
    assert s_tech_lead >= 0.50, f"Expected Tech Lead >= 0.50, got {s_tech_lead}"

    # 3. Single-source match score consistency + dynamic alias highlight spans (CPP -> C++, Golang -> Go)
    ev = client.get(
        f"/api/recommendations/{job_ids['ai']}/evidence",
        headers=headers,
        params={"resume_id": resume_id},
    )
    assert ev.status_code == 200, ev.text
    ev_body = ev.json()
    assert ev_body["score_breakdown"]["match_score"] == s_ai

    c2 = next(c for c in ev_body["jd_chunks"] if c["chunk_id"] == "c2")
    highlight_slices = {
        (hl["label"], c2["text"][hl["start_offset"] : hl["end_offset"]], hl["verification_status"])
        for hl in c2["highlights"]
    }
    # Resume has C++ (JD wrote CPP -> verified) and lacks Go (JD wrote Golang -> needs_review)
    assert ("C++", "CPP", "verified") in highlight_slices
    assert ("Go", "Golang", "needs_review") in highlight_slices
