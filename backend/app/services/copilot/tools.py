"""Five embedded Copilot tools and deterministic guardrails (Phase 5A)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

DeltaCallback = Callable[[str], Awaitable[None]]

from fastapi import HTTPException
from sqlalchemy import and_, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import SessionTransactionOrigin, load_only, selectinload

from backend.app.core.config import Settings, get_settings
from backend.app.models.community import CompanyInterviewQuestion
from backend.app.models.job import Job, JobSource, JobSourceLink
from backend.app.models.resume import Resume
from backend.app.models.session import SearchSession
from backend.app.models.skill import JobSkill
from backend.app.models.user import UserProfile
from backend.app.schemas.copilot import (
    CopilotChatRequest,
    CoverLetterCardPayload,
    InterviewSprintCardPayload,
    InterviewSprintItem,
    JobDiagnoseCardPayload,
    MockInterviewCardPayload,
    QuestionStarCardPayload,
    ResumeDiffCardPayload,
    ResumeDiffItem,
    SearchContext,
    SearchContextPatch,
    SearchResultCardPayload,
    SearchResultSummaryItem,
    SkillGapCardPayload,
    SkillGapItem,
    SkillGapResponse,
    ZeroResultCardPayload,
    ZeroResultRelaxOption,
)
from backend.app.services.apply_channels import extract_apply_channels
from backend.app.services.copilot.guardrails import (
    PLACEHOLDER_EMAIL,
    PLACEHOLDER_NAME,
    PLACEHOLDER_PHONE,
    enforce_cover_letter_placeholders,
    sanitize_for_cover_letter_polish,
    sanitize_outbound_text,
    sanitize_user_facing_jargon,
    validate_resume_rewrite_no_fabrication,
)
from backend.app.services.copilot.llm_provider import (
    CopilotLLMProvider,
    invoke_json_routed,
    invoke_stream_routed,
    resolve_model_chain,
)
from backend.app.services.freshness import (
    compute_staleness_fields,
    effective_published_at_expr,
    utc_cutoff_for_days,
)
from backend.app.services.pii_sanitizer import (
    build_outbound_resume_text,
    extract_resume_skills,
    load_skill_alias_map,
    sanitize_resume_chunks,
)
from backend.app.services.recommender import RecommendationService, _extract_user_skill_set
from backend.app.services.retriever import get_bm25_manager
from worker.pipelines.dedup import normalize_city, normalize_company_name

MAX_MOCK_ROUNDS = 3
SILENCE_GATE_MIN_VALID_JOBS = 3
SILENCE_GATE_MIN_REQUIRED = 3

# Context & history budgets (bound Prefill latency and token inflation)
MAX_STORED_HISTORY_MESSAGES = 12
MAX_PROMPT_HISTORY_ITEMS = 6
MAX_HISTORY_ENTRY_CHARS = 400
MAX_PROMPT_HISTORY_TOTAL_CHARS = 1200
MAX_USER_MESSAGE_CHARS = 800
MAX_QUESTION_TEXT_CHARS = 500
MAX_COVER_LETTER_DRAFT_CHARS = 2400
MAX_SPRINT_QUESTIONS = 8
MAX_SPRINT_QUESTION_ITEM_CHARS = 220
MAX_SPRINT_QUESTIONS_TOTAL_CHARS = 1400
MAX_MOCK_HISTORY_TURNS = 4
MAX_MOCK_ANSWER_CHARS = 600
MAX_MOCK_PROMPT_CHARS = 240
MAX_MOCK_FOLLOWUP_HISTORY_CHARS = 1400
MAX_MOCK_REVIEW_HISTORY_CHARS = 2200

# 100% static, request-invariant system prompts (Prefix Caching aligned)
_SYSTEM_PROMPT_JOB_DIAGNOSE = (
    "禁止任何寒暄或自我介绍（如“你好！我是...”），直接输出结论。"
    "用自然、客观的简体中文按以下 3 个短标题分条回答，总字数控制在 350~500 字：\n"
    "1. 匹配亮点\n2. 核心差距\n3. 待确认项\n"
    "严禁使用“录用概率”“通过率”“S_base”“Tier”“chunk_id”等术语。"
)
_SYSTEM_PROMPT_TAILOR_RESUME = (
    "禁止寒暄，直接输出严格防编造的简历改写 JSON。"
    "只能对脱敏简历中【已真实存在】的经历重组表达，严禁新增原简历没有的技术栈、工具或虚假量化指标。"
    "返回 JSON 对象：{\"items\": [{\"original_text\": \"...\", \"suggested_text\": \"...\", "
    "\"matched_jd_evidence\": \"...\", \"reason\": \"...\"}]}，最多 3 条。"
)
_SYSTEM_PROMPT_SKILL_GAP_PLAN = (
    "禁止寒暄，直接输出针对缺失高频技能的 7 天可执行复习计划 JSON。"
    "返回 JSON 对象：{\"days\": [{\"day\": \"Day 1\", \"focus\": \"...\", \"tasks\": [\"...\"]}]}。"
)
_SYSTEM_PROMPT_SKILL_GAP_STREAM = (
    "禁止任何寒暄或自我介绍，直接分条输出 3~5 点最值得优先补齐的知识与行动建议，"
    "总字数控制在 350~500 字内，语言简洁务实，严禁使用技术黑话或编造“录用概率”。"
)
_SYSTEM_PROMPT_GENERAL_QA = (
    "禁止任何寒暄或自我介绍，直接分条输出结构化、可执行的求职建议，"
    "总字数控制在 350~500 字内。严禁编造岗位数据或提及内部技术术语与“录用概率”。"
)
_SYSTEM_PROMPT_INTERVIEW_SPRINT = (
    "禁止寒暄，直接输出精炼的 Top 5 必考面试突击清单 JSON（总内容保持紧凑）。"
    "每条含：topic（简洁必考题）、risk_level（high/medium/low）、"
    "source_hint（一句话考察点）、prep_action（2~3 条结合简历的答题切入点，分号分隔）。"
    "返回 JSON 对象：{\"items\": [{\"rank\": 1, \"topic\": \"...\", "
    "\"risk_level\": \"high|medium|low\", \"source_hint\": \"...\", \"prep_action\": \"...\"}]}。"
)
_SYSTEM_PROMPT_QUESTION_STAR = (
    "你是校招面试教练。请基于候选人脱敏简历中的真实经历，用 STAR 结构组织答题框架，"
    "并列出 2 个面试官最可能继续追问的问题。严禁编造简历中不存在的数据或项目。"
    "返回 JSON 对象：{\"situation\": \"...\", \"task\": \"...\", \"action\": \"...\", "
    "\"result\": \"...\", \"followup_questions\": [\"...\", \"...\"]}。"
)
_SYSTEM_PROMPT_MOCK_FOLLOWUP = (
    "你是严格而友好的校招专业面试官，需结合目标岗位的真实行业方向与核心职责进行多轮模拟追问。"
    "请根据当前轮次、初始题目与历史对话，针对候选人最新回答提出 1 个具体、贴合该专业方向且有深度的追问问题。"
    "返回 JSON 对象：{\"interviewer_prompt\": \"...\"}。"
)
_SYSTEM_PROMPT_MOCK_REVIEW = (
    "你是校招面试官。3 轮模拟追问已全部完成，请给出客观评分与漏答要点复盘。"
    "返回 JSON 对象：{\"score\": 0-100整数, \"strengths\": [\"...\"], "
    "\"missed_points\": [\"...\"], \"summary\": \"...\"}。"
)
_SYSTEM_PROMPT_COVER_LETTER = (
    "你是专业求职邮件助手。请撰写简洁真诚、紧贴岗位需求的中文自荐信。"
    "【硬性隐私要求】凡涉及候选人姓名、邮箱、电话处，必须严格原样输出以下占位符，绝不可编造或填入真实信息："
    f"{PLACEHOLDER_NAME}、{PLACEHOLDER_EMAIL}、{PLACEHOLDER_PHONE}。"
    "严禁编造简历中未提及的技术栈或项目经历。"
    "返回 JSON 对象：{\"subject_template\": \"...\", \"body\": \"...\"}。"
)


def _truncate_text(text: str | None, max_chars: int) -> str:
    """Normalize redundant whitespace and cap text length strictly to `max_chars`."""
    if not text or max_chars <= 0:
        return ""
    cleaned = re.sub(r"[ \t]+", " ", str(text).replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars == 1:
        return "…"
    return cleaned[: max_chars - 1].rstrip() + "…"


def trim_history_messages(
    messages: list[dict[str, Any]],
    *,
    max_items: int = MAX_PROMPT_HISTORY_ITEMS,
    max_item_chars: int = MAX_HISTORY_ENTRY_CHARS,
    max_total_chars: int = MAX_PROMPT_HISTORY_TOTAL_CHARS,
) -> list[dict[str, str]]:
    """Keep the newest sanitized history items within count, per-item, and total budgets."""
    if not messages or max_items <= 0 or max_total_chars <= 0:
        return []
    selected: list[dict[str, str]] = []
    used_chars = 0
    for item in reversed(messages):
        if len(selected) >= max_items:
            break
        if not isinstance(item, dict):
            continue
        raw_text = _truncate_text(str(item.get("text") or ""), max_item_chars)
        if not raw_text:
            continue
        role = "user" if str(item.get("role") or "user") == "user" else "assistant"
        action_type = str(item.get("action_type") or "").strip()[:32]
        if used_chars + len(raw_text) > max_total_chars:
            if not selected:
                selected.append(
                    {
                        "role": role,
                        "action_type": action_type,
                        "text": _truncate_text(raw_text, max_total_chars),
                    }
                )
            break
        selected.append(
            {
                "role": role,
                "action_type": action_type,
                "text": raw_text,
            }
        )
        used_chars += len(raw_text)
    selected.reverse()
    return selected


def format_bounded_history(
    messages: list[dict[str, Any]],
    *,
    max_items: int = MAX_PROMPT_HISTORY_ITEMS,
    max_item_chars: int = MAX_HISTORY_ENTRY_CHARS,
    max_total_chars: int = MAX_PROMPT_HISTORY_TOTAL_CHARS,
) -> str:
    """Format sliding-window conversation history compactly within `max_total_chars`."""
    trimmed = trim_history_messages(
        messages,
        max_items=max_items,
        max_item_chars=max_item_chars,
        max_total_chars=max_total_chars,
    )
    if not trimmed:
        return ""
    lines: list[str] = []
    total_len = 0
    for item in reversed(trimmed):
        prefix = "用户" if item["role"] == "user" else "助手"
        line = f"- {prefix}：{item['text']}"
        extra = len(line) + (1 if lines else 0)
        if total_len + extra > max_total_chars:
            if not lines:
                lines.append(_truncate_text(line, max_total_chars))
            break
        lines.append(line)
        total_len += extra
    lines.reverse()
    return "\n".join(lines)


def format_bounded_mock_turns(
    turns: list[dict[str, Any]],
    *,
    max_turns: int = MAX_MOCK_HISTORY_TURNS,
    max_answer_chars: int = MAX_MOCK_ANSWER_CHARS,
    max_prompt_chars: int = MAX_MOCK_PROMPT_CHARS,
    max_total_chars: int = MAX_MOCK_FOLLOWUP_HISTORY_CHARS,
) -> str:
    """Format mock interview turns compactly without raw Python dict repr."""
    if not turns or max_turns <= 0 or max_total_chars <= 0:
        return ""
    valid_turns = [t for t in turns if isinstance(t, dict)][-max_turns:]
    lines: list[str] = []
    total_len = 0
    for idx, turn in enumerate(reversed(valid_turns)):
        rnd = turn.get("round") or (len(valid_turns) - idx)
        ans = _truncate_text(str(turn.get("candidate_answer") or ""), max_answer_chars)
        prompt = _truncate_text(str(turn.get("interviewer_prompt") or ""), max_prompt_chars)
        parts = [f"第{rnd}轮 候选人：{ans or '（未作答）'}"]
        if prompt:
            parts.append(f"面试官追问：{prompt}")
        line = " | ".join(parts)
        extra = len(line) + (1 if lines else 0)
        if total_len + extra > max_total_chars:
            if not lines:
                lines.append(_truncate_text(line, max_total_chars))
            break
        lines.append(line)
        total_len += extra
    lines.reverse()
    return "\n".join(lines)


def _format_gate_summary_for_prompt(gate_summary: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for g in gate_summary:
        dim = str(g.get("dimension") or "").strip()
        status = str(g.get("status") or "").strip()
        reason = _truncate_text(str(g.get("reason") or ""), 80)
        detail_bits: list[str] = []
        if g.get("jd_requirement"):
            detail_bits.append(f"要求:{_truncate_text(str(g['jd_requirement']), 40)}")
        if g.get("user_value"):
            detail_bits.append(f"当前:{_truncate_text(str(g['user_value']), 40)}")
        if reason:
            detail_bits.append(reason)
        body = "，".join(detail_bits)
        parts.append(f"{dim}={status}（{body}）" if body else f"{dim}={status}")
    return _truncate_text("；".join(parts), 400) or "暂无"


def _format_profile_prefs(user: UserProfile) -> str:
    parts: list[str] = [
        f"学历={user.education_level or '未知'}",
        f"届别={user.graduation_cohort or '未知'}",
    ]
    cities = [str(c).strip() for c in (user.target_cities or [])[:6] if str(c).strip()]
    cats = [str(c).strip() for c in (user.target_categories or [])[:6] if str(c).strip()]
    parts.append(f"城市={'、'.join(cities) if cities else '不限'}")
    parts.append(f"方向={'、'.join(cats) if cats else '不限'}")
    return "，".join(parts)

_FIELD_LABELS: dict[str, str] = {
    "city": "城市",
    "category": "岗位方向",
    "job_type": "岗位类型",
    "published_within_days": "发布时间",
    "max_internship_months": "最短实习时长",
    "source_platform": "信息来源",
    "keyword": "关键词",
}

_PLACEHOLDER_COMPANIES: frozenset[str] = frozenset(
    {"", "目标公司", "公开招聘信息", "未知公司", "招聘单位"}
)
_TITLE_BOILERPLATE_RE = re.compile(
    r"(202\d\s*年?|春季|秋季|暑期|寒假|校园|社会|公开|人才|岗位|需求|补充|招聘|启事|公告|诚聘|实习|校招|社招)+",
    re.IGNORECASE,
)

_KNOWN_CITIES: tuple[str, ...] = (
    "北京", "上海", "广州", "深圳", "杭州", "成都", "重庆", "武汉",
    "西安", "南京", "苏州", "天津", "长沙", "郑州", "青岛", "厦门",
    "合肥", "宁波", "无锡", "福州", "济南", "大连", "沈阳", "哈尔滨",
    "长春", "昆明", "贵阳", "南宁", "太原", "石家庄", "南昌", "珠海",
)

_INTENT_COVER_LETTER_RE = re.compile(r"(自荐信|自荐邮件|求职邮件|投递邮件|写.*邮件|润色.*邮件)")
_INTENT_TAILOR_RE = re.compile(r"(优化.*简历|改写.*简历|优化.*经历|改写.*经历|优化.*描述|重写.*项目)")
_INTENT_SPRINT_RE = re.compile(r"(突击包|必考题|突击清单|冲刺清单)")
_INTENT_STAR_RE = re.compile(r"(STAR|答题框架|结合.*简历.*作答)", re.IGNORECASE)
_INTENT_SKILL_GAP_RE = re.compile(
    r"(补齐|短板|缺什么|缺哪些|哪些知识|什么知识|怎么学|学什么|怎么提升|提升什么|学习计划|学习清单|复习计划|技能差距|还差什么|需要补)"
)
_INTENT_SEARCH_RE = re.compile(
    r"(找岗位|找职位|找工作|找找|有没有|搜岗|搜索岗位|筛岗|筛选|推荐.*岗位|在招|招不招|招聘|近\s*\d+\s*天|放宽|实习岗|校招岗|全职岗|月薪|薪资)"
)
_INTENT_DIAGNOSE_RE = re.compile(r"(匹配|亮点|差距|解读|分析|待确认|条件核对|适不适合|符合)")

_DAYS_CN_MAP: dict[str, int] = {"一": 1, "两": 2, "二": 2, "三": 3, "五": 5, "七": 7, "十": 10}
_DAYS_RE = re.compile(r"近\s*(\d+|一|两|二|三|五|七|十)\s*天")
_SEARCH_FILLER_RE = re.compile(
    r"(请|帮我|帮忙|麻烦|麻烦你|再|继续|重新|查一下|查查|查询|找一下|找找|搜索|搜一下|搜一搜|搜|找|筛选|筛一下|过滤|推荐|看看|看下|看|有没有|有没|还有没有|是否有|是否|是不是|在招的|在招|新发的|新发|最新|近期|最近|近\s*(?:\d+|一|两|二|三|五|七|十)\s*天|一个月|近一个月|30天|14天|7天|3天|适合我的|适合我|匹配度高的|匹配度高|比较匹配|高匹配|且基本条件符合|基本条件符合|符合条件的|相关的|相关|一些|几个|一下|一点|什么|哪些|的|岗位|职位|工作|机会|校招|全职|实习生|实习|远程|可远程|吗|呢|呀|吧|啊|！|!|？|\?|，|,|。|\.|“|”|\"|「|」|《|》)+",
    re.IGNORECASE,
)


def resolve_effective_action_type(
    req: CopilotChatRequest,
    session: SearchSession | None = None,
) -> str:
    """Resolve `action_type='auto'` deterministically without an extra LLM call."""
    if req.action_type != "auto":
        return req.action_type

    msg = (req.message or "").strip()
    if session is not None:
        mock_state = session.mock_interview_state or {}
        if (
            isinstance(mock_state, dict)
            and mock_state
            and not bool(mock_state.get("completed"))
            and 0 < int(mock_state.get("current_round") or 0) < MAX_MOCK_ROUNDS
        ):
            return "mock_interview"

    has_job = req.job_id is not None
    raw_company = (req.company_name or "").strip()
    has_valid_company = bool(raw_company and raw_company not in _PLACEHOLDER_COMPANIES)

    if has_job and _INTENT_COVER_LETTER_RE.search(msg):
        return "cover_letter"
    if has_job and _INTENT_TAILOR_RE.search(msg):
        return "tailor_resume"
    if (has_job or has_valid_company) and _INTENT_SPRINT_RE.search(msg):
        return "interview_sprint"
    if req.question_id is not None and _INTENT_STAR_RE.search(msg):
        return "question_star"
    if _INTENT_SKILL_GAP_RE.search(msg):
        return "skill_gap"
    if req.search_patch is not None or _INTENT_SEARCH_RE.search(msg):
        return "search"
    if has_job and _INTENT_DIAGNOSE_RE.search(msg):
        return "job_diagnose"
    return "general_qa"


def extract_search_patch_from_message(message: str) -> SearchContextPatch | None:
    """Deterministically parse company/keyword, city, job_type, and recency from Chinese text."""
    text = (message or "").strip()
    if not text:
        return None

    patch_kwargs: dict[str, Any] = {}

    if "一个月" in text or "近一月" in text or "30天" in text:
        patch_kwargs["published_within_days"] = 30
    else:
        m_days = _DAYS_RE.search(text)
        if m_days:
            raw_d = m_days.group(1)
            val = _DAYS_CN_MAP.get(raw_d) if raw_d in _DAYS_CN_MAP else int(raw_d)
            if val and 1 <= val <= 365:
                patch_kwargs["published_within_days"] = val

    if "远程" in text:
        patch_kwargs["job_type"] = "remote"
    elif "实习" in text:
        patch_kwargs["job_type"] = "intern"
    elif "校招" in text or "全职" in text:
        patch_kwargs["job_type"] = "fulltime"

    matched_city: str | None = None
    for c in _KNOWN_CITIES:
        if c in text:
            matched_city = c
            patch_kwargs["city"] = c
            break

    residual = text
    if matched_city:
        residual = residual.replace(matched_city, " ")
    # Extract explicit company/keyword phrases like "腾讯的岗位", "有没有华为的", "找字节跳动"
    company_hint: str | None = None
    m_co = re.search(
        r"(?:找找|找一下|查一下|搜一下|有没有|有没|还有没有|看下|看看|找|搜)\s*([A-Za-z0-9\u4e00-\u9fa5.+#-]{2,20}?)(?:的|\s|$|岗位|职位|实习|校招|全职|招聘|在招|吗|呢|？|\?)",
        text,
    )
    if m_co:
        cand = _SEARCH_FILLER_RE.sub("", m_co.group(1)).strip()
        if matched_city:
            cand = cand.replace(matched_city, "").strip()
        if len(cand) >= 2:
            company_hint = cand

    if company_hint is not None:
        patch_kwargs["keyword"] = company_hint
    else:
        cleaned = _SEARCH_FILLER_RE.sub(" ", residual)
        tokens = [t.strip() for t in cleaned.split() if len(t.strip()) >= 2]
        if tokens:
            patch_kwargs["keyword"] = tokens[0][:30]

    if not patch_kwargs:
        return None
    return SearchContextPatch(**patch_kwargs)


def _infer_company_from_job(job: Job) -> str:
    """Resolve a meaningful target company/organization name from a Job row."""
    raw_company = (job.company_name or "").strip()
    if raw_company and raw_company not in _PLACEHOLDER_COMPANIES:
        return raw_company
    raw_title = (job.title or "").strip()
    if raw_title:
        cleaned = _TITLE_BOILERPLATE_RE.sub("", raw_title).strip(" -—·()（）【】[]")
        if cleaned:
            return cleaned[:40]
        return raw_title[:40]
    return "该岗位所属单位"


@dataclass
class ToolOutcome:
    """Standardized result produced by a Copilot tool for SSE emission."""

    session_id: uuid.UUID
    narrative: str
    card: dict[str, Any] | None = None
    should_charge: bool = True
    streamed_chunks: list[str] | None = None


async def load_or_create_session(
    db: AsyncSession,
    user: UserProfile,
    session_id: uuid.UUID | None,
) -> SearchSession:
    if session_id is not None:
        existing = await db.get(SearchSession, session_id)
        if existing is None or existing.user_id != user.id:
            raise HTTPException(status_code=404, detail="未找到对应会话。")
        return existing
    session = SearchSession(
        user_id=user.id,
        version=1,
        search_context={},
        history_messages=[],
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return session


async def _release_tool_reads(db: AsyncSession) -> None:
    """End only the implicit read phase before a model call, never commit it."""
    sync = getattr(db, "sync_session", None)
    if sync is None or not sync.is_active or sync.in_nested_transaction():
        return
    txn = sync.get_transaction()
    if txn is None or txn.origin is not SessionTransactionOrigin.AUTOBEGIN:
        return
    if sync.new or sync.dirty or sync.deleted:
        return
    # A clean ORM can still have flushed changes or direct SQL writes. Only
    # release when PostgreSQL confirms this transaction has no assigned XID.
    if db.get_bind().dialect.name != "postgresql":
        return
    if not await db.scalar(select(func.pg_current_xact_id_if_assigned().is_(None))):
        return
    # Detach loaded data before rollback so rendering cards never triggers lazy IO.
    await db.reset()


async def save_session_optimistic(
    db: AsyncSession,
    session: SearchSession,
    *,
    search_context: dict[str, Any] | None = None,
    mock_interview_state: dict[str, Any] | None | object = ...,
    history_append: dict[str, Any] | None = None,
) -> SearchSession:
    """Persist session updates with optimistic version checking."""
    # A mock-interview turn may resume with a detached read snapshot. Reattach
    # the unchanged instance for refresh; the versioned UPDATE remains the writer.
    db.add(session)
    session_id = session.id
    expected_version = int(session.version or 1)
    values: dict[str, Any] = {"version": expected_version + 1}
    if search_context is not None:
        values["search_context"] = search_context
    if mock_interview_state is not ...:
        values["mock_interview_state"] = mock_interview_state
    if history_append is not None:
        hist = list(session.history_messages or [])
        hist.append(history_append)
        values["history_messages"] = trim_history_messages(
            hist,
            max_items=MAX_STORED_HISTORY_MESSAGES,
            max_item_chars=MAX_HISTORY_ENTRY_CHARS,
            max_total_chars=MAX_STORED_HISTORY_MESSAGES * MAX_HISTORY_ENTRY_CHARS,
        )

    res = await db.execute(
        update(SearchSession)
        .where(
            SearchSession.id == session.id,
            SearchSession.version == expected_version,
        )
        .values(**values)
    )
    if (res.rowcount or 0) == 1:
        await db.commit()
        await db.refresh(session)
        return session

    # Reload latest and retry once on benign concurrent update
    await db.rollback()
    fresh = await db.get(SearchSession, session_id)
    if fresh is None:
        raise HTTPException(status_code=404, detail="会话不存在，请重新发起对话。")
    retry_values = dict(values)
    retry_values["version"] = int(fresh.version or 1) + 1
    await db.execute(
        update(SearchSession)
        .where(SearchSession.id == fresh.id, SearchSession.version == fresh.version)
        .values(**retry_values)
    )
    await db.commit()
    await db.refresh(fresh)
    return fresh


def apply_search_context_patch(
    current: SearchContext,
    patch: SearchContextPatch | None,
) -> SearchContext:
    """Apply Pydantic v2 `model_fields_set` 3-state partial patch."""
    if patch is None:
        return current
    merged = current.model_dump()
    for field_name in patch.model_fields_set:
        merged[field_name] = getattr(patch, field_name)
    return SearchContext.model_validate(merged)


async def resolve_active_resume(
    db: AsyncSession,
    user: UserProfile,
    resume_id: uuid.UUID | None,
    *,
    required: bool = True,
    with_embeddings: bool = False,
) -> Resume | None:
    stmt = select(Resume).where(Resume.user_id == user.id)
    if with_embeddings:
        stmt = stmt.options(selectinload(Resume.embeddings))
    if resume_id is not None:
        stmt = stmt.where(Resume.id == resume_id)
    else:
        stmt = stmt.order_by(desc(Resume.is_active), desc(Resume.created_at)).limit(1)
    resume = (await db.execute(stmt)).scalar_one_or_none()
    if resume is None and required:
        if resume_id is not None:
            raise HTTPException(status_code=404, detail="未找到指定简历，请先上传或切换简历。")
        raise HTTPException(status_code=404, detail="请先上传一份简历后再使用该功能。")
    return resume


async def _load_job(db: AsyncSession, job_id: uuid.UUID | None, *options: Any) -> Job:
    if job_id is None:
        raise HTTPException(status_code=422, detail="请先选择要分析的目标岗位。")
    if not options:
        # Prompt-only actions need no relationships or JSON evidence payloads.
        options = (load_only(Job.title, Job.company_name, Job.description_clean),)
    stmt = select(Job).options(*options).where(Job.id == job_id)
    job = (await db.execute(stmt)).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=404, detail="未找到对应岗位。")
    return job


def _build_search_conditions(ctx: SearchContext) -> list[Any]:
    conds: list[Any] = [Job.is_active.is_(True)]
    if ctx.city:
        norm_c = normalize_city(ctx.city) or ctx.city.strip()
        conds.append(Job.city.ilike(f"%{norm_c}%"))
    if ctx.category:
        conds.append(Job.category.ilike(f"%{ctx.category.strip()}%"))
    if ctx.job_type:
        jt = ctx.job_type.strip().lower()
        if jt == "intern":
            conds.append(
                or_(
                    Job.employment_type.ilike("%intern%"),
                    Job.employment_type.ilike("%实习%"),
                    Job.title.ilike("%实习%"),
                )
            )
        elif jt == "fulltime":
            conds.append(
                or_(
                    Job.employment_type.ilike("%full%"),
                    Job.employment_type.ilike("%全职%"),
                    Job.employment_type.ilike("%校招%"),
                )
            )
        else:
            conds.append(Job.employment_type.ilike(f"%{ctx.job_type.strip()}%"))
    if ctx.published_within_days is not None:
        cutoff = utc_cutoff_for_days(ctx.published_within_days)
        conds.append(effective_published_at_expr() >= cutoff)
    if ctx.source_platform:
        src_exists = (
            select(1)
            .select_from(JobSourceLink)
            .join(JobSource, JobSource.id == JobSourceLink.source_id)
            .where(
                JobSourceLink.job_id == Job.id,
                JobSource.source_platform == ctx.source_platform.strip(),
            )
            .exists()
        )
        conds.append(src_exists)
    if ctx.keyword:
        kw = f"%{ctx.keyword.strip()}%"
        conds.append(
            or_(
                Job.title.ilike(kw),
                Job.company_name.ilike(kw),
                Job.description_clean.ilike(kw),
                Job.city.ilike(kw),
                Job.category.ilike(kw),
            )
        )
    return conds


def _within_month_limit(payload: dict[str, Any] | None, max_months: int) -> bool:
    """Only a verified, parseable minimum can exclude a job."""
    hr = (payload or {}).get("hard_requirements") or {}
    req = hr.get("min_internship_months")
    if isinstance(req, dict) and (req.get("evidence") or {}).get("status") == "verified":
        try:
            return int(req.get("raw_value")) <= max_months
        except (TypeError, ValueError):
            pass
    return True


async def _count_search_probes(db: AsyncSession, contexts: list[SearchContext]) -> list[int]:
    """Batch all relaxations and skill substitutions in one pass over jobs."""
    if not contexts:
        return []
    # Source filters use correlated EXISTS, so every job occurs exactly once.
    matches = [and_(*_build_search_conditions(ctx)) for ctx in contexts]
    if all(ctx.max_internship_months is None for ctx in contexts):
        stmt = select(*(func.count().filter(match) for match in matches)).select_from(Job)
        return list((await db.execute(stmt.where(Job.is_active.is_(True)))).one())

    # Keep Python int() semantics for untrusted evidence on both SQLite and PG.
    # Project only the payload and flags, never whole jobs or source collections.
    stmt = select(Job.extracted_payload, *matches).where(or_(*matches))
    counts = [0] * len(contexts)
    for payload, *flags in await db.execute(stmt):
        for i, matched in enumerate(flags):
            limit = contexts[i].max_internship_months
            if matched and (limit is None or _within_month_limit(payload, limit)):
                counts[i] += 1
    return counts


async def run_search_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
) -> ToolOutcome:
    """Tool 1: Conversational search with 3-state Partial Patch, NL filter extraction & zero-result probe."""
    prev_ctx = SearchContext.model_validate(session.search_context or {})
    effective_patch = req.search_patch
    if effective_patch is None and (req.message or "").strip():
        effective_patch = extract_search_patch_from_message(req.message)
    merged_ctx = apply_search_context_patch(prev_ctx, effective_patch)

    conds = _build_search_conditions(merged_ctx)
    order = (desc(Job.published_at), desc(Job.created_at))
    summary = select(
        Job.id, Job.title, Job.company_name, Job.city, Job.category, Job.salary_raw,
        effective_published_at_expr().label("effective_published_at"),
    )
    max_months = merged_ctx.max_internship_months
    if max_months is None:
        stmt = summary.add_columns(func.count().over().label("total"))
        matched_rows = (await db.execute(stmt.where(*conds).order_by(*order).limit(10))).all()
        total = matched_rows[0].total if matched_rows else 0
    else:
        stmt = select(Job.id, Job.extracted_payload).where(*conds).order_by(*order)
        total = 0
        top_ids = []
        for job_id, payload in await db.execute(stmt):
            if _within_month_limit(payload, max_months):
                total += 1
                if total <= 10:
                    top_ids.append(job_id)
        matched_rows = []
        if top_ids:
            rows = await db.execute(summary.where(Job.id.in_(top_ids)))
            by_id = {row.id: row for row in rows}
            matched_rows = [by_id[jid] for jid in top_ids if jid in by_id]

    # Persist the exact merged context WITHOUT silently dropping any user condition.
    merged_dict = merged_ctx.model_dump()
    session = await save_session_optimistic(
        db,
        session,
        search_context=merged_dict,
        history_append={
            "role": "user",
            "action_type": "search",
            "text": sanitize_outbound_text(req.message, user),
        },
    )

    if total == 0:
        relax_options: list[ZeroResultRelaxOption] = []
        active_fields = [f for f in _FIELD_LABELS if merged_dict.get(f) is not None]
        probes = [merged_ctx.model_copy(update={f: None}) for f in active_fields]
        kw_val = (merged_dict.get("keyword") or "").strip()
        skills: list[str] = []
        if kw_val:
            resume = await resolve_active_resume(db, user, req.resume_id, required=False)
            if resume is not None:
                raw_skills = (resume.parsed_profile or {}).get("extracted_skills") or []
                for raw in list(raw_skills)[:8]:
                    sk = str(raw).strip()
                    if sk and sk.lower() != kw_val.lower():
                        skills.append(sk)
                        probes.append(merged_ctx.model_copy(update={"keyword": sk}))

        counts = await _count_search_probes(db, probes)
        for field_name, cnt in zip(active_fields, counts):
            relax_options.append(
                ZeroResultRelaxOption(
                    field=field_name,
                    label=f"放宽「{_FIELD_LABELS[field_name]}」条件",
                    current_value=merged_dict[field_name],
                    resulting_count=cnt,
                    apply_patch={field_name: None},
                )
            )
        relax_options.sort(key=lambda x: (-x.resulting_count, x.field))

        # Keep the first two positive skills in resume order, after the sorted chips.
        for sk, sk_cnt in zip(skills, counts[len(active_fields):]):
            if sk_cnt > 0:
                relax_options.append(
                    ZeroResultRelaxOption(
                        field="keyword",
                        label=f"改按相似技术栈「{sk}」搜岗",
                        current_value=kw_val,
                        resulting_count=sk_cnt,
                        apply_patch={"keyword": sk},
                    )
                )
                if len(relax_options) == len(active_fields) + 2:
                    break

        zero_msg = (
            f"当前岗位库暂未收录「{kw_val}」相关在招岗位。我不会擅自删减你的条件，你可以点击下方任意建议放宽筛选或按相似技术栈查看在招岗位："
            if kw_val
            else "当前筛选条件下暂时没有找到岗位。我不会擅自删减你的条件，你可以点击下方任意建议试着放宽单一条件："
        )
        card = ZeroResultCardPayload(
            current_context=merged_dict,
            total_matched=0,
            message=zero_msg,
            relaxation_options=relax_options,
        )
        return ToolOutcome(
            session_id=session.id,
            narrative=card.message,
            card=card.model_dump(),
            should_charge=True,
        )

    items: list[SearchResultSummaryItem] = []
    for job in matched_rows:
        _, days_since, _ = compute_staleness_fields(job.effective_published_at)
        items.append(
            SearchResultSummaryItem(
                job_id=str(job.id),
                title=job.title,
                company_name=job.company_name,
                city=job.city,
                category=job.category,
                salary_raw=job.salary_raw,
                days_since_published=days_since,
            )
        )

    suggestions = []
    if merged_ctx.published_within_days is None:
        suggestions.append("只看近 7 天发布的新岗位")
    if merged_ctx.city is None:
        suggestions.append("按期望城市进一步聚焦")
    suggestions.append("对感兴趣岗位查看匹配详情")

    card_ok = SearchResultCardPayload(
        current_context=merged_dict,
        total_matched=total,
        items=items,
        exploration_suggestions=suggestions,
    )
    narrative = f"已为你找到 {total} 个符合当前条件的活跃岗位，你可以点击任意岗位查看原文匹配依据或继续微调筛选。"
    return ToolOutcome(
        session_id=session.id,
        narrative=narrative,
        card=card_ok.model_dump(),
        should_charge=True,
    )


async def run_job_diagnose_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
    on_delta: DeltaCallback | None = None,
) -> ToolOutcome:
    """Tool 2: Single-job dual-sided evidence deep diagnosis (true streaming, no fabricated probabilities)."""
    job = await _load_job(
        db, req.job_id,
        selectinload(Job.job_skills),
        selectinload(Job.embeddings),
        selectinload(Job.source_links).selectinload(JobSourceLink.source).load_only(JobSource.url),
    )
    resume = await resolve_active_resume(db, user, req.resume_id, with_embeddings=True)
    assert resume is not None

    ev = RecommendationService(
        db_session=db,
        bm25_manager=get_bm25_manager(),
    ).build_match_evidence(
        job=job, resume=resume, user=user
    )
    match_pct = int(round(ev.score_breakdown.match_score * 100))

    gate_summary = [
        {
            "dimension": g.dimension,
            "status": g.status,
            "jd_requirement": g.job_requirement,
            "user_value": g.user_value,
            "reason": sanitize_user_facing_jargon(g.reason),
        }
        for g in ev.gate_checks
    ]

    safe_user_msg = _truncate_text(
        sanitize_outbound_text(req.message, user), MAX_USER_MESSAGE_CHARS
    )
    jd_excerpt = _truncate_text(
        sanitize_outbound_text(job.description_clean or "", user), 900
    )
    history_block = format_bounded_history(list(session.history_messages or []))
    history_ctx = f"近期对话摘要：\n{history_block}\n" if history_block else ""
    user_prompt = (
        f"岗位：{job.title}（{job.company_name or '公开招聘单位'}）\n"
        f"综合匹配参考分：{match_pct}%\n"
        f"已命中技能：{', '.join(ev.matched_skills[:20]) or '暂无'}\n"
        f"缺失核心技能：{', '.join(ev.missing_required_skills[:15]) or '暂无'}\n"
        f"缺失加分技能：{', '.join(ev.missing_preferred_skills[:10]) or '暂无'}\n"
        f"基本条件核对：{_format_gate_summary_for_prompt(gate_summary)}\n"
        f"岗位原文节选（已脱敏）：\n{jd_excerpt or '暂无原文详情'}\n"
        f"{history_ctx}"
        f"用户追问：{safe_user_msg or '解读匹配亮点、短板和待确认项。'}"
    )

    await _release_tool_reads(db)
    cfg = settings or get_settings()
    chain = resolve_model_chain("job_diagnose", cfg)
    chunks: list[str] = []
    async for delta in invoke_stream_routed(
        llm,
        system_prompt=_SYSTEM_PROMPT_JOB_DIAGNOSE,
        user_prompt=user_prompt,
        model_chain=chain,
        action_type="job_diagnose",
        max_tokens=700,
    ):
        clean = sanitize_user_facing_jargon(delta)
        if clean:
            chunks.append(clean)
            if on_delta is not None:
                await on_delta(clean)
    narrative = sanitize_user_facing_jargon("".join(chunks).strip())
    if not narrative:
        narrative = f"该岗位与你当前简历的综合匹配参考分为 {match_pct}%。"

    card = JobDiagnoseCardPayload(
        job_id=str(job.id),
        title=job.title,
        company_name=job.company_name,
        match_percent=match_pct,
        matched_skills=ev.matched_skills,
        missing_required_skills=ev.missing_required_skills,
        missing_preferred_skills=ev.missing_preferred_skills,
        gate_summary=gate_summary,
    )
    return ToolOutcome(
        session_id=session.id,
        narrative=narrative,
        card=card.model_dump(),
        streamed_chunks=(None if on_delta is not None and chunks else (chunks if chunks else [narrative])),
        should_charge=True,
    )


async def run_tailor_resume_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
) -> ToolOutcome:
    """Tool 3: Anti-fabrication targeted resume rewrite Diff card."""
    job = await _load_job(db, req.job_id, selectinload(Job.job_skills))
    resume = await resolve_active_resume(db, user, req.resume_id, required=True)
    assert resume is not None

    outbound_resume = build_outbound_resume_text(
        sanitize_resume_chunks(resume.resume_chunks or [])
    )
    verified_reqs = [
        f"{jsk.raw_skill_name}（{'必选' if jsk.requirement_type == 'mandatory' else '加分'}）"
        for jsk in (job.job_skills or [])
        if jsk.verification_status == "verified"
    ]
    if not verified_reqs:
        verified_reqs = extract_resume_skills(job.description_clean)[:8]

    verified_reqs = verified_reqs[:15]
    safe_user_msg = _truncate_text(
        sanitize_outbound_text(req.message, user), MAX_USER_MESSAGE_CHARS
    )
    outbound_resume_ctx = _truncate_text(outbound_resume, 2000)
    user_prompt = (
        f"目标岗位：{job.title}（{job.company_name or '公开招聘单位'}）\n"
        f"岗位已核验要求：{'、'.join(verified_reqs) or '通用岗位职责'}\n"
        f"脱敏简历原文：\n{outbound_resume_ctx}\n"
        f"用户要求：{safe_user_msg or '围绕目标岗位精炼表述，禁止编造。'}"
    )

    await _release_tool_reads(db)
    cfg = settings or get_settings()
    result = await invoke_json_routed(
        llm,
        system_prompt=_SYSTEM_PROMPT_TAILOR_RESUME,
        user_prompt=user_prompt,
        model_chain=resolve_model_chain("tailor_resume", cfg),
        action_type="tailor_resume",
        max_tokens=1100,
    )
    raw_items = result.get("items") or []
    diff_items: list[ResumeDiffItem] = []
    all_passed = True

    for entry in raw_items[:4]:
        if not isinstance(entry, dict):
            continue
        orig_txt = sanitize_user_facing_jargon(str(entry.get("original_text") or "").strip())
        sugg_txt = sanitize_user_facing_jargon(str(entry.get("suggested_text") or "").strip())
        ev_txt = sanitize_user_facing_jargon(
            str(entry.get("matched_jd_evidence") or "").strip()
        )
        reason_txt = sanitize_user_facing_jargon(str(entry.get("reason") or "").strip())
        if not orig_txt or not sugg_txt:
            continue
        passed, blocked = validate_resume_rewrite_no_fabrication(
            outbound_resume, sugg_txt
        )
        warning_msg: str | None = None
        if not passed:
            all_passed = False
            warning_msg = (
                f"检测到改写建议中出现了原简历未提及的技能或指标（{'、'.join(blocked)}），"
                "请务必核实后再决定是否采用。"
            )
        diff_items.append(
            ResumeDiffItem(
                original_text=orig_txt,
                suggested_text=sugg_txt,
                matched_jd_evidence=ev_txt,
                reason=reason_txt,
                fact_check_passed=passed,
                blocked_terms=blocked,
                warning=warning_msg,
            )
        )

    card = ResumeDiffCardPayload(
        job_id=str(job.id),
        resume_id=str(resume.id),
        all_checks_passed=all_passed,
        items=diff_items,
    )
    narrative = (
        "已为你生成可核对的简历优化对比卡片，所有建议均标注对应岗位要求与事实校验结果。"
        if all_passed
        else "已生成简历优化建议，但其中部分表述触发了防编造提醒，请重点核对标记项。"
    )
    return ToolOutcome(
        session_id=session.id,
        narrative=narrative,
        card=card.model_dump(),
        should_charge=True,
    )


async def evaluate_silence_gate(
    db: AsyncSession,
    user: UserProfile,
    resume_id: uuid.UUID | None = None,
) -> SkillGapResponse:
    """Deterministic cross-job common skill gap check (silent unless K>=3 and N>=3)."""
    resume = await resolve_active_resume(db, user, resume_id, required=False)
    return await _evaluate_resume_gaps(db, resume)


async def _evaluate_resume_gaps(db: AsyncSession, resume: Resume | None) -> SkillGapResponse:
    user_skills_lower = _extract_user_skill_set(resume) if resume is not None else set()
    alias_map, _ = load_skill_alias_map()

    rows = list(
        (
            await db.execute(
                select(Job)
                .options(
                    load_only(Job.id),
                    selectinload(Job.job_skills).load_only(
                        JobSkill.raw_skill_name, JobSkill.requirement_type,
                        JobSkill.is_required, JobSkill.verification_status,
                    ),
                )
                .where(Job.is_active.is_(True))
                .order_by(desc(Job.published_at), desc(Job.created_at))
                .limit(100)
            )
        )
        .scalars()
        .unique()
        .all()
    )

    valid_job_ids: set[uuid.UUID] = set()
    skill_job_sets: dict[str, set[uuid.UUID]] = {}
    skill_display: dict[str, str] = {}

    for job in rows:
        verified_skills = [
            jsk
            for jsk in (job.job_skills or [])
            if jsk.verification_status == "verified"
        ]
        if not verified_skills:
            continue
        valid_job_ids.add(job.id)
        for jsk in verified_skills:
            is_mandatory = jsk.requirement_type == "mandatory" or bool(jsk.is_required)
            if not is_mandatory:
                continue
            raw_name = jsk.raw_skill_name.strip()
            canonical = alias_map.get(raw_name.lower(), raw_name)
            canon_key = canonical.lower()
            skill_display.setdefault(canon_key, canonical)
            skill_job_sets.setdefault(canon_key, set()).add(job.id)

    k_valid = len(valid_job_ids)
    if k_valid < SILENCE_GATE_MIN_VALID_JOBS:
        return SkillGapResponse(
            triggered=False,
            valid_job_count=k_valid,
            threshold_min_jobs=SILENCE_GATE_MIN_VALID_JOBS,
            threshold_min_required=SILENCE_GATE_MIN_REQUIRED,
            items=[],
            message=None,
        )

    gap_items: list[SkillGapItem] = []
    for canon_key, job_ids in skill_job_sets.items():
        if canon_key in user_skills_lower:
            continue
        n_req = len(job_ids)
        if n_req >= SILENCE_GATE_MIN_REQUIRED:
            ratio = round(n_req / k_valid, 4)
            gap_items.append(
                SkillGapItem(
                    skill_name=skill_display[canon_key],
                    required_count=n_req,
                    valid_job_count=k_valid,
                    ratio=ratio,
                )
            )

    gap_items.sort(key=lambda x: (-x.ratio, -x.required_count, x.skill_name))
    if not gap_items:
        return SkillGapResponse(
            triggered=False,
            valid_job_count=k_valid,
            threshold_min_jobs=SILENCE_GATE_MIN_VALID_JOBS,
            threshold_min_required=SILENCE_GATE_MIN_REQUIRED,
            items=[],
            message=None,
        )

    top_names = "、".join(it.skill_name for it in gap_items[:3])
    return SkillGapResponse(
        triggered=True,
        valid_job_count=k_valid,
        threshold_min_jobs=SILENCE_GATE_MIN_VALID_JOBS,
        threshold_min_required=SILENCE_GATE_MIN_REQUIRED,
        items=gap_items,
        message=f"在近期 {k_valid} 个可核验岗位中，以下高频技能在你的简历中暂未体现：{top_names}。",
    )


async def run_skill_gap_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
    on_delta: DeltaCallback | None = None,
) -> ToolOutcome:
    """Tool 4: Common skill gap insight (free alert, optional streaming advice or 7-day study plan)."""
    resume = await resolve_active_resume(db, user, req.resume_id, required=False)
    gap = await _evaluate_resume_gaps(db, resume)
    study_plan: list[dict[str, Any]] = []
    should_charge = False
    streamed_chunks: list[str] = []

    if req.include_study_plan and gap.triggered and gap.items:
        should_charge = True
        top_skills = "、".join(i.skill_name for i in gap.items[:5])
        safe_goal = _truncate_text(
            sanitize_outbound_text(req.message, user), MAX_USER_MESSAGE_CHARS
        )
        user_prompt = f"重点补齐技能：{top_skills}\n用户补充目标：{safe_goal}"
        await _release_tool_reads(db)
        cfg = settings or get_settings()
        res = await invoke_json_routed(
            llm,
            system_prompt=_SYSTEM_PROMPT_SKILL_GAP_PLAN,
            user_prompt=user_prompt,
            model_chain=resolve_model_chain("skill_gap", cfg),
            action_type="skill_gap",
            max_tokens=900,
        )
        raw_days = res.get("days") or []
        for idx, d in enumerate(raw_days[:7], start=1):
            if isinstance(d, dict):
                study_plan.append(
                    {
                        "day": str(d.get("day") or f"Day {idx}"),
                        "focus": sanitize_user_facing_jargon(str(d.get("focus") or "")),
                        "tasks": [
                            sanitize_user_facing_jargon(str(t))
                            for t in (d.get("tasks") or [])[:4]
                        ],
                    }
                )
    elif (req.message or "").strip() and not req.include_study_plan:
        # Free-form knowledge/skill-gap question -> stream advice using the same resume.
        outbound_resume = (
            build_outbound_resume_text(sanitize_resume_chunks(resume.resume_chunks or []))
            if resume is not None
            else "暂无已上传简历"
        )
        user_skills = (
            "、".join(str(s) for s in ((resume.parsed_profile or {}).get("extracted_skills") or [])[:15])
            if resume is not None
            else "暂无"
        )
        job_hint = ""
        if req.job_id is not None:
            job = await _load_job(db, req.job_id)
            job_hint = (
                f"目标岗位：{job.title}（{job.company_name or '公开招聘单位'}）\n"
                f"岗位原文节选：{_truncate_text(sanitize_outbound_text(job.description_clean or '', user), 800)}\n"
            )
        gap_summary = (
            "、".join(f"{it.skill_name}({it.required_count}/{it.valid_job_count})" for it in gap.items[:5])
            if gap.triggered and gap.items
            else "暂无达到统计门槛的高频共性缺口，请结合用户目标与简历内容给出提升建议"
        )
        safe_question = _truncate_text(
            sanitize_outbound_text(req.message, user), MAX_USER_MESSAGE_CHARS
        )
        user_prompt = (
            f"用户问题：{safe_question}\n"
            f"求职偏好：{_format_profile_prefs(user)}\n"
            f"当前简历技能：{user_skills}\n"
            f"岗位池共性短板统计：{gap_summary}\n"
            f"{job_hint}"
            f"脱敏简历要点：\n{_truncate_text(outbound_resume, 1500)}"
        )
        await _release_tool_reads(db)
        cfg = settings or get_settings()
        try:
            async for delta in invoke_stream_routed(
                llm,
                system_prompt=_SYSTEM_PROMPT_SKILL_GAP_STREAM,
                user_prompt=user_prompt,
                model_chain=resolve_model_chain("skill_gap", cfg),
                action_type="skill_gap",
                max_tokens=750,
            ):
                clean = sanitize_user_facing_jargon(delta)
                if clean:
                    streamed_chunks.append(clean)
                    if on_delta is not None:
                        await on_delta(clean)
        except Exception:
            if not streamed_chunks:
                raise

    card = SkillGapCardPayload(
        triggered=gap.triggered,
        valid_job_count=gap.valid_job_count,
        items=gap.items,
        study_plan=study_plan,
    )
    streamed_text = sanitize_user_facing_jargon("".join(streamed_chunks).strip())
    if streamed_text:
        narrative = streamed_text
    else:
        narrative = (
            gap.message
            if gap.triggered and gap.message
            else "当前岗位样本下未发现达到提醒门槛的共性技能短板，保持现有节奏即可。"
        )
    return ToolOutcome(
        session_id=session.id,
        narrative=narrative,
        card=card.model_dump() if (gap.triggered or study_plan) else None,
        streamed_chunks=(None if on_delta is not None and streamed_chunks else (streamed_chunks or None)),
        should_charge=should_charge,
    )


async def run_general_qa_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
    on_delta: DeltaCallback | None = None,
) -> ToolOutcome:
    """General streaming Copilot QA grounded in active sanitized resume & optional job context."""
    resume = await resolve_active_resume(db, user, req.resume_id, required=False)
    outbound_resume = (
        build_outbound_resume_text(sanitize_resume_chunks(resume.resume_chunks or []))
        if resume is not None
        else "暂无已上传简历"
    )
    job_ctx = ""
    if req.job_id is not None:
        job = await _load_job(db, req.job_id)
        job_ctx = (
            f"关联岗位：{job.title}（{job.company_name or '公开招聘单位'}）\n"
            f"岗位节选：{_truncate_text(sanitize_outbound_text(job.description_clean or '', user), 800)}\n"
        )
    history_block = format_bounded_history(list(session.history_messages or []))
    history_ctx = f"近期对话摘要：\n{history_block}\n" if history_block else ""
    safe_question = _truncate_text(
        sanitize_outbound_text(req.message, user), MAX_USER_MESSAGE_CHARS
    )
    user_prompt = (
        f"用户问题：{safe_question}\n"
        f"求职偏好：{_format_profile_prefs(user)}\n"
        f"{job_ctx}"
        f"{history_ctx}"
        f"脱敏简历要点：\n{_truncate_text(outbound_resume, 1600)}"
    )
    await _release_tool_reads(db)
    cfg = settings or get_settings()
    chunks: list[str] = []
    async for delta in invoke_stream_routed(
        llm,
        system_prompt=_SYSTEM_PROMPT_GENERAL_QA,
        user_prompt=user_prompt,
        model_chain=resolve_model_chain("general_qa", cfg),
        action_type="general_qa",
        max_tokens=750,
    ):
        clean = sanitize_user_facing_jargon(delta)
        if clean:
            chunks.append(clean)
            if on_delta is not None:
                await on_delta(clean)
    narrative = sanitize_user_facing_jargon("".join(chunks).strip())
    if not narrative:
        narrative = "暂未能生成有效建议，请补充更具体的求职问题后重试。"
    return ToolOutcome(
        session_id=session.id,
        narrative=narrative,
        card=None,
        streamed_chunks=(None if on_delta is not None and chunks else (chunks if chunks else [narrative])),
        should_charge=True,
    )


async def run_interview_sprint_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
) -> ToolOutcome:
    """Tool 5A: Company interview crash-prep pack (Top 5 risk-ranked topics)."""
    company = (req.company_name or "").strip()
    if company in _PLACEHOLDER_COMPANIES:
        company = ""
    job: Job | None = None
    if req.job_id is not None:
        job = await _load_job(db, req.job_id)
        if not company:
            company = _infer_company_from_job(job)
    if not company:
        raise HTTPException(status_code=422, detail="请指定目标公司或岗位。")

    norm_co = normalize_company_name(company) or company.lower()
    q_rows = list(
        (
            await db.execute(
                select(CompanyInterviewQuestion)
                .where(
                    CompanyInterviewQuestion.status.in_(("published", "approved")),
                    or_(
                        CompanyInterviewQuestion.normalized_company_name == norm_co,
                        CompanyInterviewQuestion.company_name.ilike(f"%{company}%"),
                    ),
                )
                .order_by(desc(CompanyInterviewQuestion.created_at))
                .limit(20)
            )
        )
        .scalars()
        .all()
    )

    resume = await resolve_active_resume(db, user, req.resume_id, required=False)
    outbound_resume = (
        build_outbound_resume_text(sanitize_resume_chunks(resume.resume_chunks or []))
        if resume is not None
        else "暂无已上传简历"
    )
    question_lines: list[str] = []
    question_chars = 0
    for q in q_rows[:MAX_SPRINT_QUESTIONS]:
        line = (
            f"- [{q.interview_round}/{q.question_type}] "
            f"{_truncate_text(q.question_text, MAX_SPRINT_QUESTION_ITEM_CHARS)}"
        )
        extra = len(line) + (1 if question_lines else 0)
        if question_chars + extra > MAX_SPRINT_QUESTIONS_TOTAL_CHARS:
            if not question_lines:
                question_lines.append(_truncate_text(line, MAX_SPRINT_QUESTIONS_TOTAL_CHARS))
            break
        question_lines.append(line)
        question_chars += extra
    jd_context = (
        f"{job.title}：{_truncate_text(sanitize_outbound_text(job.description_clean or '', user), 800)}"
        if job is not None
        else "未指定具体岗位"
    )

    user_prompt = (
        f"目标单位：{company}\n"
        f"目标岗位：{jd_context}\n"
        f"站内真题（{len(q_rows)} 条）：\n"
        + ("\n".join(question_lines) if question_lines else "暂无站内真题，请按岗位要点规划")
        + f"\n脱敏简历要点：\n{_truncate_text(outbound_resume, 1500)}"
    )

    await _release_tool_reads(db)
    cfg = settings or get_settings()
    res = await invoke_json_routed(
        llm,
        system_prompt=_SYSTEM_PROMPT_INTERVIEW_SPRINT,
        user_prompt=user_prompt,
        model_chain=resolve_model_chain("interview_sprint", cfg),
        action_type="interview_sprint",
        max_tokens=1100,
    )
    items: list[InterviewSprintItem] = []
    for idx, entry in enumerate((res.get("items") or [])[:5], start=1):
        if not isinstance(entry, dict):
            continue
        rl = str(entry.get("risk_level") or "high").lower()
        if rl not in ("high", "medium", "low"):
            rl = "high"
        items.append(
            InterviewSprintItem(
                rank=idx,
                topic=sanitize_user_facing_jargon(str(entry.get("topic") or "")),
                risk_level=rl,  # type: ignore[arg-type]
                source_hint=sanitize_user_facing_jargon(
                    str(entry.get("source_hint") or "")
                ),
                prep_action=sanitize_user_facing_jargon(
                    str(entry.get("prep_action") or "")
                ),
            )
        )

    card = InterviewSprintCardPayload(
        company_name=company,
        question_count_used=len(q_rows),
        items=items,
    )
    narrative = f"已结合 {company} 的 {len(q_rows)} 条站内面经与你的简历要点，生成 Top {len(items)} 必考突击清单。"
    return ToolOutcome(
        session_id=session.id,
        narrative=narrative,
        card=card.model_dump(),
        should_charge=True,
    )


async def run_question_star_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
) -> ToolOutcome:
    """Tool 5B: Single interview question STAR framework grounded in real resume."""
    q_text = sanitize_outbound_text(req.message, user).strip()
    if req.question_id is not None:
        q_row = await db.get(CompanyInterviewQuestion, req.question_id)
        if q_row is None:
            raise HTTPException(status_code=404, detail="未找到指定面试题。")
        q_text = q_row.question_text
    if not q_text:
        raise HTTPException(status_code=422, detail="请选择一道面试题或输入题目内容。")

    resume = await resolve_active_resume(db, user, req.resume_id, required=False)
    outbound_resume = (
        build_outbound_resume_text(sanitize_resume_chunks(resume.resume_chunks or []))
        if resume is not None
        else "暂无已上传简历"
    )

    user_prompt = (
        f"面试题：{_truncate_text(q_text, MAX_QUESTION_TEXT_CHARS)}\n"
        f"脱敏简历：\n{_truncate_text(outbound_resume, 2000)}"
    )

    await _release_tool_reads(db)
    cfg = settings or get_settings()
    res = await invoke_json_routed(
        llm,
        system_prompt=_SYSTEM_PROMPT_QUESTION_STAR,
        user_prompt=user_prompt,
        model_chain=resolve_model_chain("question_star", cfg),
        action_type="question_star",
        max_tokens=800,
    )
    followups = [
        sanitize_user_facing_jargon(str(f))
        for f in (res.get("followup_questions") or [])[:2]
    ]
    card = QuestionStarCardPayload(
        question_text=q_text,
        situation=sanitize_user_facing_jargon(str(res.get("situation") or "")),
        task=sanitize_user_facing_jargon(str(res.get("task") or "")),
        action=sanitize_user_facing_jargon(str(res.get("action") or "")),
        result=sanitize_user_facing_jargon(str(res.get("result") or "")),
        followup_questions=followups,
    )
    return ToolOutcome(
        session_id=session.id,
        narrative="已结合你的真实经历整理 STAR 答题框架与 2 个高频追问点。",
        card=card.model_dump(),
        should_charge=True,
    )


async def run_mock_interview_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
) -> ToolOutcome:
    """Tool 5C: Server-enforced 3-round AI mock interview state machine."""
    state = dict(session.mock_interview_state or {})
    if req.reset_mock or not state:
        q_text = sanitize_outbound_text(req.mock_question or "", user).strip()
        company = (req.company_name or "").strip()
        if req.question_id is not None:
            q_row = await db.get(CompanyInterviewQuestion, req.question_id)
            if q_row is not None:
                q_text = q_row.question_text
                company = company or q_row.company_name
        state = {
            "question_id": str(req.question_id) if req.question_id else None,
            "company_name": company or "目标公司",
            "question_text": q_text or "请介绍你最有代表性的项目",
            "current_round": 0,
            "completed": False,
            "turns": [],
            "final_review": None,
        }

    # Hard cap guard: block round 4+ without calling LLM or charging quota.
    if bool(state.get("completed")) or int(state.get("current_round") or 0) >= MAX_MOCK_ROUNDS:
        review = state.get("final_review") or {}
        card = MockInterviewCardPayload(
            round=MAX_MOCK_ROUNDS,
            max_rounds=MAX_MOCK_ROUNDS,
            is_final=True,
            already_completed=True,
            score=review.get("score"),
            strengths=list(review.get("strengths") or []),
            missed_points=list(review.get("missed_points") or []),
            summary=str(
                review.get("summary")
                or "本轮 3 轮模拟追问已收束，你可以点击重新开始或换一道题目练习。"
            ),
        )
        return ToolOutcome(
            session_id=session.id,
            narrative="本道题的 3 轮模拟追问已完成，如需继续练习可重置后开启新题目。",
            card=card.model_dump(),
            should_charge=False,
        )

    next_round = int(state.get("current_round") or 0) + 1
    safe_answer = sanitize_outbound_text(req.message, user)
    turns = list(state.get("turns") or [])
    turns.append({"round": next_round, "candidate_answer": safe_answer})

    if next_round < MAX_MOCK_ROUNDS:
        prior_history = format_bounded_mock_turns(
            turns[:-1], max_total_chars=MAX_MOCK_FOLLOWUP_HISTORY_CHARS
        )
        history_block = f"历史轮次：\n{prior_history}\n" if prior_history else ""
        user_prompt = (
            f"当前轮次：第 {next_round}/{MAX_MOCK_ROUNDS} 轮\n"
            f"初始题目：{_truncate_text(str(state.get('question_text') or ''), MAX_QUESTION_TEXT_CHARS)}\n"
            f"{history_block}"
            f"候选人本轮回答：{_truncate_text(safe_answer, MAX_MOCK_ANSWER_CHARS)}"
        )
        await _release_tool_reads(db)
        cfg = settings or get_settings()
        res = await invoke_json_routed(
            llm,
            system_prompt=_SYSTEM_PROMPT_MOCK_FOLLOWUP,
            user_prompt=user_prompt,
            model_chain=resolve_model_chain(
                "mock_interview", cfg, mock_round=next_round
            ),
            action_type="mock_interview",
            max_tokens=500,
        )
        prompt_text = sanitize_user_facing_jargon(
            str(res.get("interviewer_prompt") or "请进一步说明你在该方案中的关键权衡与验证过程。")
        )
        turns[-1]["interviewer_prompt"] = prompt_text
        state["current_round"] = next_round
        state["turns"] = turns
        session = await save_session_optimistic(
            db, session, mock_interview_state=state
        )
        card = MockInterviewCardPayload(
            round=next_round,
            max_rounds=MAX_MOCK_ROUNDS,
            is_final=False,
            interviewer_prompt=prompt_text,
        )
        return ToolOutcome(
            session_id=session.id,
            narrative="",
            card=card.model_dump(),
            should_charge=(next_round == 1),
        )

    # Round 3: MUST automatically conclude with score + missed points review card.
    all_turns_text = format_bounded_mock_turns(
        turns, max_total_chars=MAX_MOCK_REVIEW_HISTORY_CHARS
    )
    user_prompt = (
        f"初始题目：{_truncate_text(str(state.get('question_text') or ''), MAX_QUESTION_TEXT_CHARS)}\n"
        f"完整 3 轮对话：\n{all_turns_text}"
    )
    await _release_tool_reads(db)
    cfg = settings or get_settings()
    res = await invoke_json_routed(
        llm,
        system_prompt=_SYSTEM_PROMPT_MOCK_REVIEW,
        user_prompt=user_prompt,
        model_chain=resolve_model_chain(
            "mock_interview", cfg, mock_round=next_round
        ),
        action_type="mock_interview",
        max_tokens=800,
    )
    raw_score = res.get("score", 75)
    try:
        score = max(0, min(100, int(raw_score)))
    except (TypeError, ValueError):
        score = 75
    strengths = [
        sanitize_user_facing_jargon(str(s)) for s in (res.get("strengths") or [])[:4]
    ]
    missed = [
        sanitize_user_facing_jargon(str(m)) for m in (res.get("missed_points") or [])[:4]
    ]
    summary = sanitize_user_facing_jargon(
        str(res.get("summary") or "已完成 3 轮模拟追问，建议重点补齐上述漏答要点。")
    )

    final_review = {
        "score": score,
        "strengths": strengths,
        "missed_points": missed,
        "summary": summary,
    }
    state["current_round"] = MAX_MOCK_ROUNDS
    state["completed"] = True
    state["turns"] = turns
    state["final_review"] = final_review
    session = await save_session_optimistic(
        db, session, mock_interview_state=state
    )
    card = MockInterviewCardPayload(
        round=MAX_MOCK_ROUNDS,
        max_rounds=MAX_MOCK_ROUNDS,
        is_final=True,
        score=score,
        strengths=strengths,
        missed_points=missed,
        summary=summary,
    )
    return ToolOutcome(
        session_id=session.id,
        narrative="",
        card=card.model_dump(),
        should_charge=False,
    )


async def run_cover_letter_tool(
    db: AsyncSession,
    user: UserProfile,
    session: SearchSession,
    req: CopilotChatRequest,
    llm: CopilotLLMProvider,
    settings: Settings | None = None,
) -> ToolOutcome:
    """Tool 5D: Cover letter generation & secondary re-polish with strict placeholders."""
    job = await _load_job(
        db, req.job_id,
        selectinload(Job.source_links).selectinload(JobSourceLink.source).load_only(JobSource.url),
    )
    resume = await resolve_active_resume(db, user, req.resume_id, required=True)
    assert resume is not None

    outbound_resume = build_outbound_resume_text(
        sanitize_resume_chunks(resume.resume_chunks or [])
    )
    is_polished = bool((req.draft_text or "").strip())
    safe_draft = (
        sanitize_for_cover_letter_polish(req.draft_text or "", user)
        if is_polished
        else ""
    )
    safe_msg = sanitize_for_cover_letter_polish(req.message, user)

    safe_draft_ctx = _truncate_text(safe_draft, MAX_COVER_LETTER_DRAFT_CHARS)
    safe_msg_ctx = _truncate_text(safe_msg, MAX_USER_MESSAGE_CHARS)
    if is_polished:
        user_prompt = (
            f"目标岗位：{job.title}（{job.company_name or '公开招聘单位'}）\n"
            f"待润色草稿（已脱敏）：\n{safe_draft_ctx}\n"
            f"润色要求：{safe_msg_ctx or '保持原意，更加专业简练，保留所有占位符。'}\n"
            f"脱敏简历参考：\n{_truncate_text(outbound_resume, 1500)}"
        )
    else:
        job_excerpt = _truncate_text(
            sanitize_outbound_text(job.description_clean or "", user), 900
        )
        user_prompt = (
            f"目标岗位：{job.title}（{job.company_name or '公开招聘单位'}）\n"
            f"岗位摘要：{job_excerpt}\n"
            f"脱敏简历要点：\n{_truncate_text(outbound_resume, 1800)}\n"
            f"补充说明：{safe_msg_ctx or '突出最匹配的项目亮点，正文 250~380 字。'}"
        )

    await _release_tool_reads(db)
    cfg = settings or get_settings()
    res = await invoke_json_routed(
        llm,
        system_prompt=_SYSTEM_PROMPT_COVER_LETTER,
        user_prompt=user_prompt,
        model_chain=resolve_model_chain("cover_letter", cfg),
        action_type="cover_letter",
        max_tokens=900,
    )
    subject = sanitize_user_facing_jargon(
        str(
            res.get("subject_template")
            or f"应聘 {job.title} - {PLACEHOLDER_NAME}"
        ).strip()
    )
    subject = sanitize_for_cover_letter_polish(subject, user)
    body, placeholders_used = enforce_cover_letter_placeholders(
        str(res.get("body") or ""), user
    )

    source_urls = [
        lnk.source.url
        for lnk in (job.source_links or [])
        if getattr(lnk, "source", None) is not None and lnk.source.url
    ]
    apply_channels = extract_apply_channels(
        description_clean=job.description_clean or "",
        description_chunks=job.description_chunks,
        source_urls=source_urls,
    )
    recipient_email = (
        apply_channels.apply_emails[0] if apply_channels.apply_emails else None
    )

    card = CoverLetterCardPayload(
        job_id=str(job.id),
        job_title=job.title,
        company_name=job.company_name,
        recipient_email=recipient_email,
        subject_template=subject,
        body=body,
        placeholders_used=placeholders_used,
        is_polished=is_polished,
    )
    narrative = (
        "已完成自荐信二次润色，个人联系方式已自动保留占位符以便你在浏览器本地回填。"
        if is_polished
        else "已生成自荐信初稿，你可以直接在线编辑并在发送前于本地自动回填真实姓名与联系方式。"
    )
    return ToolOutcome(
        session_id=session.id,
        narrative=narrative,
        card=card.model_dump(),
        should_charge=True,
    )
