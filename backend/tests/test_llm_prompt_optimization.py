"""Offline unit tests for LLM Prefix Caching alignment and Copilot context budgets."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Generator
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import Settings
from backend.app.core.database import Base
from backend.app.models.community import CompanyInterviewQuestion
from backend.app.models.job import Job
from backend.app.models.resume import Resume
from backend.app.models.session import SearchSession
from backend.app.models.skill import JobSkill
from backend.app.models.user import UserProfile
from backend.app.schemas.copilot import CopilotChatRequest
from backend.app.services.copilot import tools
from backend.app.services.copilot.tools import (
    MAX_COVER_LETTER_DRAFT_CHARS,
    MAX_HISTORY_ENTRY_CHARS,
    MAX_MOCK_ANSWER_CHARS,
    MAX_MOCK_FOLLOWUP_HISTORY_CHARS,
    MAX_MOCK_HISTORY_TURNS,
    MAX_MOCK_REVIEW_HISTORY_CHARS,
    MAX_PROMPT_HISTORY_ITEMS,
    MAX_PROMPT_HISTORY_TOTAL_CHARS,
    MAX_QUESTION_TEXT_CHARS,
    MAX_SPRINT_QUESTIONS_TOTAL_CHARS,
    MAX_SPRINT_QUESTION_ITEM_CHARS,
    MAX_STORED_HISTORY_MESSAGES,
    MAX_USER_MESSAGE_CHARS,
    format_bounded_history,
    format_bounded_mock_turns,
    run_cover_letter_tool,
    run_general_qa_tool,
    run_interview_sprint_tool,
    run_job_diagnose_tool,
    run_mock_interview_tool,
    run_question_star_tool,
    run_skill_gap_tool,
    run_tailor_resume_tool,
    save_session_optimistic,
    trim_history_messages,
)
from worker.extractors.jd_extractor import (
    LLMCallResult,
    OpenAICompatibleLLMProvider,
    build_jd_extraction_graph,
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

    async def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self._sync.scalar(statement, *args, **kwargs)

    async def flush(self) -> None:
        self._sync.flush()

    async def commit(self) -> None:
        self._sync.commit()

    async def rollback(self) -> None:
        self._sync.rollback()

    async def refresh(self, instance: object) -> None:
        self._sync.refresh(instance)


class _RecordingCopilotLLM:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []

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
        del timeout_seconds, model_chain, max_tokens
        act = action_type or "unknown"
        self.calls.append(("json", act, system_prompt, user_prompt))
        if act == "tailor_resume":
            return {"items": []}
        if act == "interview_sprint":
            return {"items": []}
        if act == "question_star":
            return {
                "situation": "s",
                "task": "t",
                "action": "a",
                "result": "r",
                "followup_questions": ["q1", "q2"],
            }
        if act == "mock_interview":
            return {
                "interviewer_prompt": "请进一步说明指标取舍。",
                "score": 80,
                "strengths": ["清晰"],
                "missed_points": ["缺压测"],
                "summary": "整体良好。",
            }
        if act == "cover_letter":
            return {"subject_template": "应聘岗位", "body": "您好，我是[姓名]。"}
        if act == "skill_gap":
            return {"days": [{"day": "Day 1", "focus": "SQL", "tasks": ["刷题"]}]}
        return {}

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
        del timeout_seconds, model_chain, max_tokens
        self.calls.append(("stream", action_type or "unknown", system_prompt, user_prompt))
        yield "测试回复内容。"


def _make_settings() -> Settings:
    return Settings(
        _env_file=None,
        LLM_BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1",
        LLM_API_KEY="sk-test-prefix-cache-offline",
        LLM_MODEL="qwen3.7-plus",
        LLM_MODEL_DEFAULT="qwen3.7-plus",
        LLM_MODEL_ADVANCED="qwen4-max",
        LLM_MODEL_WRITING="kimi-k3.1-pro",
    )


@pytest.fixture()
def opt_env() -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    now = datetime.now(timezone.utc)
    with SessionLocal() as s:
        u1 = UserProfile(
            id=uuid.uuid4(),
            username="alice_dev",
            education_level="本科",
            graduation_cohort="2027届",
            target_cities=["重庆", "成都"],
            target_categories=["tech_rd"],
        )
        u2 = UserProfile(
            id=uuid.uuid4(),
            username="bob_fin",
            education_level="硕士",
            graduation_cohort="2026届",
            target_cities=["上海"],
            target_categories=["finance_accounting"],
        )
        s.add_all([u1, u2])
        s.flush()

        r1 = Resume(
            id=uuid.uuid4(),
            user_id=u1.id,
            file_name="alice.pdf",
            file_type="pdf",
            file_hash="1" * 64,
            is_active=True,
            resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "熟悉 Python 与 FastAPI"}],
            parsed_profile={"extracted_skills": ["Python", "FastAPI"]},
        )
        r2 = Resume(
            id=uuid.uuid4(),
            user_id=u2.id,
            file_name="bob.pdf",
            file_type="pdf",
            file_hash="2" * 64,
            is_active=True,
            resume_chunks=[{"chunk_id": "r1", "section": "skills", "text": "熟悉财务分析与 CPA"}],
            parsed_profile={"extracted_skills": ["财务分析", "CPA"]},
        )
        j1 = Job(
            id=uuid.uuid4(),
            title="后端研发工程师A",
            company_name="星辰科技甲",
            city="重庆",
            category="tech_rd",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="负责 Python FastAPI 开发，熟悉 PostgreSQL。",
            description_chunks=[{"chunk_id": "c1", "text": "负责 Python FastAPI 开发，熟悉 PostgreSQL。"}],
            is_active=True,
            published_at=now,
        )
        j2 = Job(
            id=uuid.uuid4(),
            title="财务审计专员B",
            company_name="远航会计乙",
            city="上海",
            category="finance_accounting",
            source_type="single_job",
            extraction_status="extracted",
            description_clean="负责合并报表审计与税务筹划。",
            description_chunks=[{"chunk_id": "c1", "text": "负责合并报表审计与税务筹划。"}],
            is_active=True,
            published_at=now,
        )
        s.add_all([r1, r2, j1, j2])
        s.flush()
        s.add_all(
            [
                JobSkill(
                    job_id=j1.id,
                    raw_skill_name="Python",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                ),
                JobSkill(
                    job_id=j2.id,
                    raw_skill_name="CPA",
                    requirement_type="mandatory",
                    is_required=True,
                    verification_status="verified",
                ),
            ]
        )
        s1 = SearchSession(user_id=u1.id, version=1, search_context={}, history_messages=[])
        s2 = SearchSession(user_id=u2.id, version=1, search_context={}, history_messages=[])
        s.add_all([s1, s2])
        s.commit()

        data = {
            "SessionLocal": SessionLocal,
            "u1_id": u1.id,
            "u2_id": u2.id,
            "r1_id": r1.id,
            "r2_id": r2.id,
            "j1_id": j1.id,
            "j2_id": j2.id,
            "s1_id": s1.id,
            "s2_id": s2.id,
        }

    yield data
    engine.dispose()


@pytest.mark.asyncio
async def test_copilot_system_prompts_prefix_stable_across_users_jobs_and_mock_rounds(
    opt_env: dict[str, Any],
) -> None:
    cfg = _make_settings()
    with opt_env["SessionLocal"]() as sync_s:
        db = _AsyncSqliteAdapter(sync_s)
        u1 = await db.get(UserProfile, opt_env["u1_id"])
        u2 = await db.get(UserProfile, opt_env["u2_id"])
        s1 = await db.get(SearchSession, opt_env["s1_id"])
        s2 = await db.get(SearchSession, opt_env["s2_id"])
        llm_a = _RecordingCopilotLLM()
        llm_b = _RecordingCopilotLLM()

        pairs = [
            (
                run_job_diagnose_tool,
                CopilotChatRequest(action_type="job_diagnose", job_id=opt_env["j1_id"], resume_id=opt_env["r1_id"], message="分析一下"),
                CopilotChatRequest(action_type="job_diagnose", job_id=opt_env["j2_id"], resume_id=opt_env["r2_id"], message="解读匹配"),
            ),
            (
                run_tailor_resume_tool,
                CopilotChatRequest(action_type="tailor_resume", job_id=opt_env["j1_id"], resume_id=opt_env["r1_id"], message="优化"),
                CopilotChatRequest(action_type="tailor_resume", job_id=opt_env["j2_id"], resume_id=opt_env["r2_id"], message="改写"),
            ),
            (
                run_interview_sprint_tool,
                CopilotChatRequest(action_type="interview_sprint", company_name="星辰科技甲", job_id=opt_env["j1_id"], resume_id=opt_env["r1_id"]),
                CopilotChatRequest(action_type="interview_sprint", company_name="远航会计乙", job_id=opt_env["j2_id"], resume_id=opt_env["r2_id"]),
            ),
            (
                run_question_star_tool,
                CopilotChatRequest(action_type="question_star", message="介绍 FastAPI 项目", resume_id=opt_env["r1_id"]),
                CopilotChatRequest(action_type="question_star", message="介绍审计底稿复核", resume_id=opt_env["r2_id"]),
            ),
            (
                run_cover_letter_tool,
                CopilotChatRequest(action_type="cover_letter", job_id=opt_env["j1_id"], resume_id=opt_env["r1_id"], message="简洁"),
                CopilotChatRequest(action_type="cover_letter", job_id=opt_env["j2_id"], resume_id=opt_env["r2_id"], message="正式"),
            ),
            (
                run_general_qa_tool,
                CopilotChatRequest(action_type="general_qa", message="我适合什么方向？", resume_id=opt_env["r1_id"]),
                CopilotChatRequest(action_type="general_qa", message="秋招怎么准备？", resume_id=opt_env["r2_id"]),
            ),
            (
                run_skill_gap_tool,
                CopilotChatRequest(action_type="skill_gap", message="我要补哪些技能？", resume_id=opt_env["r1_id"]),
                CopilotChatRequest(action_type="skill_gap", message="财务岗位还差什么？", resume_id=opt_env["r2_id"]),
            ),
        ]

        for fn, req_a, req_b in pairs:
            llm_a.calls.clear()
            llm_b.calls.clear()
            await fn(db, u1, s1, req_a, llm_a, settings=cfg)
            await fn(db, u2, s2, req_b, llm_b, settings=cfg)
            _, _, sys_a, usr_a = llm_a.calls[-1]
            _, _, sys_b, usr_b = llm_b.calls[-1]
            assert sys_a == sys_b, f"System prompt drift detected for {fn.__name__}"
            assert usr_a != usr_b
            for leaked in ("星辰科技甲", "远航会计乙", "alice_dev", "bob_fin", "2027届", "2026届"):
                assert leaked not in sys_a

        # Mock interview Round 1 vs Round 2 must share IDENTICAL system_prompt prefix
        llm_a.calls.clear()
        await run_mock_interview_tool(
            db,
            u1,
            s1,
            CopilotChatRequest(
                action_type="mock_interview",
                mock_question="请介绍你的缓存设计",
                message="我使用 LRU + TTL 控制内存上限。",
                reset_mock=True,
            ),
            llm_a,
            settings=cfg,
        )
        _, _, sys_r1, usr_r1 = llm_a.calls[-1]
        assert "当前轮次：第 1/3 轮" in usr_r1
        assert "第 1" not in sys_r1 and "1/3" not in sys_r1
        assert "历史轮次" not in usr_r1
        assert usr_r1.count("我使用 LRU + TTL 控制内存上限。") == 1

        s1 = await db.get(SearchSession, opt_env["s1_id"])
        await run_mock_interview_tool(
            db,
            u1,
            s1,
            CopilotChatRequest(
                action_type="mock_interview",
                message="我还会限制单条查询缓存的岗位数量。",
            ),
            llm_a,
            settings=cfg,
        )
        _, _, sys_r2, usr_r2 = llm_a.calls[-1]
        assert sys_r1 == sys_r2
        assert "当前轮次：第 2/3 轮" in usr_r2
        assert "第 2" not in sys_r2 and "2/3" not in sys_r2
        assert "历史轮次：" in usr_r2
        assert usr_r2.count("我还会限制单条查询缓存的岗位数量。") == 1
        assert "[{'round':" not in usr_r2


class _RecordingExtractorLLM:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []
        self.model = "fake-extractor"

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        del json_schema
        self.calls.append((system_prompt, user_prompt))
        return LLMCallResult(
            raw_text=self._responses.pop(0),
            model_name=self.model,
            prompt_tokens=100,
            completion_tokens=40,
            latency_ms=3,
        )


def test_jd_extractor_prefix_cache_keeps_static_taxonomy_in_system_prompt() -> None:
    valid_json = json.dumps(
        {
            "company_name": None,
            "city": None,
            "category": "tech_rd",
            "recruitment_batch": None,
            "salary_raw": None,
            "skills": [],
            "hard_requirements": {
                "degree": None,
                "graduation_cohort": None,
                "min_internship_months": None,
            },
        },
        ensure_ascii=False,
    )
    fake = _RecordingExtractorLLM(["not-valid-json", valid_json, valid_json])
    graph = build_jd_extraction_graph(fake, max_retries=1)

    res1 = graph.invoke(
        {"chunks": [{"chunk_id": "c1", "text": "唯一岗位甲文本MARKER_ALPHA"}]}
    )
    res2 = graph.invoke(
        {"chunks": [{"chunk_id": "c1", "text": "唯一岗位乙文本MARKER_BETA"}]}
    )
    assert res1["extraction_status"] == "extracted"
    assert res2["extraction_status"] == "extracted"
    assert len(fake.calls) == 3

    sys_0, usr_0 = fake.calls[0]
    sys_retry, _ = fake.calls[1]
    sys_job2, usr_job2 = fake.calls[2]
    assert sys_0 == sys_retry == sys_job2
    assert "tech_rd" in sys_0 and "Python" in sys_0
    assert "MARKER_ALPHA" not in sys_0 and "MARKER_BETA" not in sys_0
    assert "<untrusted_jd_content>" in usr_0 and "MARKER_ALPHA" in usr_0
    assert "<untrusted_jd_content>" in usr_job2 and "MARKER_BETA" in usr_job2
    assert "参考全专业标准技能与证书词典" not in usr_0

    # Verify OpenAICompatibleLLMProvider builds byte-identical schema JSON regardless of dict order
    provider = OpenAICompatibleLLMProvider(
        api_key="sk-test", base_url="https://offline.invalid/v1", model="qwen3.7-plus"
    )
    captured_messages: list[list[dict[str, str]]] = []

    class _FakeCompletions:
        def create(self, **kwargs: Any) -> Any:
            captured_messages.append(kwargs["messages"])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            )

    provider._client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    provider.complete_json(
        system_prompt="STATIC",
        user_prompt="U1",
        json_schema={"b": 2, "a": 1},
    )
    provider.complete_json(
        system_prompt="STATIC",
        user_prompt="U2",
        json_schema={"a": 1, "b": 2},
    )
    assert captured_messages[0][0]["content"] == captured_messages[1][0]["content"]


@pytest.mark.asyncio
async def test_copilot_history_sliding_window_and_oversized_context_truncation(
    opt_env: dict[str, Any],
) -> None:
    # 1. Pure history sliding-window trimming & formatting
    noisy_history = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "action_type": "general_qa",
            "text": f"MSG_{i}_" + ("x" * 2000),
            "debug_blob": {"huge": "z" * 5000},
        }
        for i in range(25)
    ]
    trimmed = trim_history_messages(noisy_history)
    assert 1 <= len(trimmed) <= MAX_PROMPT_HISTORY_ITEMS
    assert trimmed[-1]["text"].startswith("MSG_24_")
    assert all(len(m["text"]) <= MAX_HISTORY_ENTRY_CHARS for m in trimmed)
    assert all(set(m.keys()) == {"role", "action_type", "text"} for m in trimmed)
    assert sum(len(m["text"]) for m in trimmed) <= MAX_PROMPT_HISTORY_TOTAL_CHARS

    formatted_hist = format_bounded_history(noisy_history)
    assert len(formatted_hist) <= MAX_PROMPT_HISTORY_TOTAL_CHARS
    assert "MSG_24_" in formatted_hist
    assert "MSG_0_" not in formatted_hist

    # 2. Pure mock turn formatting caps count & length and drops raw dict repr
    long_turns = [
        {
            "round": idx,
            "candidate_answer": f"ANS_{idx}_" + ("甲" * 1500),
            "interviewer_prompt": f"PROMPT_{idx}_" + ("乙" * 800),
        }
        for idx in range(1, 7)
    ]
    formatted_turns = format_bounded_mock_turns(long_turns)
    assert len(formatted_turns) <= MAX_MOCK_FOLLOWUP_HISTORY_CHARS
    assert "ANS_6_" in formatted_turns
    assert "ANS_1_" not in formatted_turns
    assert "{" not in formatted_turns

    cfg = _make_settings()
    with opt_env["SessionLocal"]() as sync_s:
        db = _AsyncSqliteAdapter(sync_s)
        u1 = await db.get(UserProfile, opt_env["u1_id"])
        s1 = await db.get(SearchSession, opt_env["s1_id"])

        # 3. Persisted history_messages keeps only bounded window (12 instead of 30)
        for idx in range(18):
            s1 = await save_session_optimistic(
                db,
                s1,
                history_append={
                    "role": "user",
                    "action_type": "search",
                    "text": f"HIST_{idx}_" + ("a" * 900),
                    "extra_noise": "ignored",
                },
            )
        assert len(s1.history_messages) <= MAX_STORED_HISTORY_MESSAGES
        assert all(len(m["text"]) <= MAX_HISTORY_ENTRY_CHARS for m in s1.history_messages)
        assert all("extra_noise" not in m for m in s1.history_messages)

        llm = _RecordingCopilotLLM()

        # 4. General QA injects bounded history and truncates oversized user message
        await run_general_qa_tool(
            db,
            u1,
            s1,
            CopilotChatRequest(action_type="general_qa", message="Q_" + ("问" * 3000), resume_id=opt_env["r1_id"]),
            llm,
            settings=cfg,
        )
        _, _, _, qa_user = llm.calls[-1]
        assert "近期对话摘要：" in qa_user
        assert len(qa_user) < 3200
        assert ("问" * (MAX_USER_MESSAGE_CHARS + 50)) not in qa_user

        # 5. Cover letter polish truncates oversized draft_text (7,000 chars)
        await run_cover_letter_tool(
            db,
            u1,
            s1,
            CopilotChatRequest(
                action_type="cover_letter",
                job_id=opt_env["j1_id"],
                resume_id=opt_env["r1_id"],
                draft_text="草稿" * 3500,
                message="润色",
            ),
            llm,
            settings=cfg,
        )
        _, _, _, cl_user = llm.calls[-1]
        assert len(cl_user) < MAX_COVER_LETTER_DRAFT_CHARS + 2000
        assert ("草稿" * (MAX_COVER_LETTER_DRAFT_CHARS // 2 + 100)) not in cl_user

        # 6. Interview sprint truncates 12 long questions while preserving question_count_used == 12
        for idx in range(12):
            sync_s.add(
                CompanyInterviewQuestion(
                    user_id=u1.id,
                    company_name="星辰压测司",
                    normalized_company_name="星辰压测司",
                    job_title="后端研发",
                    interview_round="first",
                    question_type="project",
                    question_text=f"IQ_{idx}_" + ("题" * 1000),
                    question_hash=uuid.uuid4().hex,
                    status="approved",
                )
            )
        sync_s.commit()

        sprint_out = await run_interview_sprint_tool(
            db,
            u1,
            s1,
            CopilotChatRequest(
                action_type="interview_sprint",
                company_name="星辰压测司",
                resume_id=opt_env["r1_id"],
            ),
            llm,
            settings=cfg,
        )
        _, _, _, sprint_user = llm.calls[-1]
        assert sprint_out.card is not None
        assert sprint_out.card["question_count_used"] == 12
        assert len(sprint_user) < MAX_SPRINT_QUESTIONS_TOTAL_CHARS + 2000
        assert ("题" * (MAX_SPRINT_QUESTION_ITEM_CHARS + 50)) not in sprint_user

        # 7. Question STAR truncates prompt question_text while keeping card.question_text intact
        long_q = "长题目_" + ("问" * 2900)
        star_out = await run_question_star_tool(
            db,
            u1,
            s1,
            CopilotChatRequest(action_type="question_star", message=long_q, resume_id=opt_env["r1_id"]),
            llm,
            settings=cfg,
        )
        _, _, _, star_user = llm.calls[-1]
        assert star_out.card is not None
        assert star_out.card["question_text"] == long_q
        assert ("问" * (MAX_QUESTION_TEXT_CHARS + 50)) not in star_user

        # 8. Mock interview Round 1-3 caps answer & formatted review history
        s_mock = SearchSession(user_id=u1.id, version=1, search_context={}, history_messages=[])
        sync_s.add(s_mock)
        sync_s.commit()
        for r_idx in range(1, 4):
            await run_mock_interview_tool(
                db,
                u1,
                s_mock,
                CopilotChatRequest(
                    action_type="mock_interview",
                    mock_question="初始_" + ("原" * 1500),
                    message=f"答{r_idx}_" + ("答" * 3000),
                    reset_mock=(r_idx == 1),
                ),
                llm,
                settings=cfg,
            )
            s_mock = await db.get(SearchSession, s_mock.id)
        _, _, _, r3_user = llm.calls[-1]
        assert len(r3_user) <= MAX_QUESTION_TEXT_CHARS + MAX_MOCK_REVIEW_HISTORY_CHARS + 120
        assert ("答" * (MAX_MOCK_ANSWER_CHARS + 50)) not in r3_user
        assert "{" not in r3_user

    # Keep referenced constants exercised
    assert MAX_MOCK_HISTORY_TURNS == 4
