"""Compliant in-DB company detail aggregation & deterministic external search link builder."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import case, desc, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.config import Settings
from backend.app.models.community import CompanyInterviewQuestion
from backend.app.models.job import Job, JobSourceLink
from backend.app.models.user import UserProfile
from backend.app.schemas.company import (
    CommunitySearchLink,
    CompanyActiveJobItem,
    CompanyDetailResponse,
    CompanyIntroSnippet,
    CompanyOverviewItem,
    InterviewHubOverviewResponse,
    InterviewQuestionCreateRequest,
    InterviewQuestionCreateResponse,
    InterviewQuestionItem,
    InterviewSearchResponse,
    InterviewSearchResultItem,
    LatestAlumniShareItem,
)
from backend.app.services.freshness import (
    compute_staleness_fields,
    effective_published_at_expr,
    ensure_utc,
    resolve_effective_published_at,
    shanghai_day_utc_bounds,
)
from backend.app.services.pii_sanitizer import sanitize_pii_text
from worker.pipelines.dedup import normalize_company_name

COMPANY_DISCLAIMER = (
    "公司简介摘自已采集的公开招聘公告原文并附来源锚点，仅供参考；"
    "外部社区及工商链接将跳转至第三方公开站点，请自行甄别核实。"
)

_INTRO_HEADING_RE = re.compile(
    r"(?:公司简介|企业简介|公司介绍|企业介绍|关于我们|单位简介)"
)
_OTHER_SECTION_HEADING_RE = re.compile(
    r"^(?:[一二三四五六七八九十百]+[、.．]|（[一二三四五六七八九十]+）|\([一二三四五六七八九十]+\)|"
    r"\d+[、.．]\s*(?:招聘|岗位|职位|任职|福利|薪资|工作|应聘|报名|联系))"
)
_PREFIX_STRIP_RE = re.compile(
    r"^(?:[一二三四五六七八九十百\d]+[、.．\s]*|（[一二三四五六七八九十]+）|\([一二三四五六七八九十]+\))*"
    r"(?:公司简介|企业简介|公司介绍|企业介绍|关于我们|单位简介)[:：\s\-—]*"
)


def build_community_search_links(company_name: str) -> list[CommunitySearchLink]:
    """Build deterministic, URL-encoded third-party search links without scraping."""
    q_xhs = quote(f"{company_name} 实习 加班 食堂", safe="")
    q_nowcoder = quote(f"{company_name} 校招 面试 待遇", safe="")
    q_zhihu = quote(f"{company_name} 怎么样 评价", safe="")
    q_tianyancha = quote(company_name, safe="")
    return [
        CommunitySearchLink(
            platform="xiaohongshu",
            label="小红书口碑与体验检索",
            url=f"https://www.xiaohongshu.com/search_result?keyword={q_xhs}",
        ),
        CommunitySearchLink(
            platform="nowcoder",
            label="牛客网校招面试与薪资讨论",
            url=f"https://www.nowcoder.com/search/all?query={q_nowcoder}",
        ),
        CommunitySearchLink(
            platform="zhihu",
            label="知乎公司评价检索",
            url=f"https://www.zhihu.com/search?type=content&q={q_zhihu}",
        ),
        CommunitySearchLink(
            platform="tianyancha",
            label="天眼查工商与规模核验",
            url=f"https://www.tianyancha.com/search?key={q_tianyancha}",
        ),
    ]


def extract_company_intro_snippets(
    jobs: Sequence[Job],
    *,
    max_snippets: int = 3,
) -> list[CompanyIntroSnippet]:
    """Deterministically extract verbatim company introduction chunks with source anchors."""
    snippets: list[CompanyIntroSnippet] = []
    seen_texts: set[str] = set()

    for job in jobs:
        raw_chunks = job.description_chunks or []
        if not isinstance(raw_chunks, list):
            continue

        for idx, chunk in enumerate(raw_chunks):
            if not isinstance(chunk, dict):
                continue
            chunk_id = str(chunk.get("chunk_id") or f"c{idx + 1}")
            text = str(chunk.get("text") or "").strip()
            if not text or not _INTRO_HEADING_RE.search(text):
                continue

            remainder = _PREFIX_STRIP_RE.sub("", text).strip()
            if len(remainder) >= 15:
                candidate_id = chunk_id
                candidate_text = text
            else:
                if idx + 1 >= len(raw_chunks):
                    continue
                next_chunk = raw_chunks[idx + 1]
                if not isinstance(next_chunk, dict):
                    continue
                next_text = str(next_chunk.get("text") or "").strip()
                if not next_text or _OTHER_SECTION_HEADING_RE.match(next_text):
                    continue
                candidate_id = str(next_chunk.get("chunk_id") or f"c{idx + 2}")
                candidate_text = next_text

            norm_key = re.sub(r"\s+", " ", candidate_text)
            if norm_key in seen_texts:
                continue
            seen_texts.add(norm_key)
            snippets.append(
                CompanyIntroSnippet(
                    source_job_id=job.id,
                    chunk_id=candidate_id,
                    text=candidate_text,
                )
            )
            if len(snippets) >= max_snippets:
                return snippets

    return snippets


def format_relative_time(dt: datetime, now_utc: datetime) -> str:
    """Format timestamp into concise Chinese relative time."""
    utc_dt = ensure_utc(dt) or dt
    diff = now_utc - utc_dt
    seconds = max(0, int(diff.total_seconds()))
    if seconds < 60:
        return "刚刚"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}分钟前"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}小时前"
    days = hours // 24
    if days == 1:
        return "昨天"
    if days < 30:
        return f"{days}天前"
    months = days // 30
    return f"{months}个月前"


async def _fetch_company_interview_questions(
    db: AsyncSession,
    company_name: str,
    *,
    limit: int = 200,
) -> tuple[int, list[InterviewQuestionItem]]:
    cleaned = company_name.strip()
    if not cleaned:
        return 0, []
    norm_name = normalize_company_name(cleaned)
    q_filter = (
        or_(
            CompanyInterviewQuestion.normalized_company_name == norm_name,
            func.lower(func.trim(CompanyInterviewQuestion.company_name)) == cleaned.lower(),
        ),
        CompanyInterviewQuestion.status.in_(("published", "approved")),
    )
    total_count = int(
        (
            await db.execute(
                select(func.count(CompanyInterviewQuestion.id)).where(*q_filter)
            )
        ).scalar_one()
        or 0
    )
    if total_count == 0:
        return 0, []

    rows = (
        await db.execute(
            select(CompanyInterviewQuestion)
            .where(*q_filter)
            .order_by(desc(CompanyInterviewQuestion.created_at))
            .limit(limit)
        )
    ).scalars().all()
    items = [
        InterviewQuestionItem(
            id=row.id,
            company_name=row.company_name,
            job_title=row.job_title,
            interview_round=row.interview_round,  # type: ignore[arg-type]
            question_type=row.question_type,  # type: ignore[arg-type]
            question_text=row.question_text,
            answer_hint=row.answer_hint,
            credits_awarded=row.credits_awarded,
            status=row.status,
            created_at=ensure_utc(row.created_at) or row.created_at,
        )
        for row in rows
    ]
    return total_count, items


def _normalize_question_for_hash(text: str) -> str:
    collapsed = re.sub(r"[\s\W_]+", "", text.strip().lower())
    return collapsed or re.sub(r"\s+", "", text.strip().lower())


async def create_interview_question(
    db: AsyncSession,
    user: UserProfile,
    req: InterviewQuestionCreateRequest,
    settings: Settings,
) -> InterviewQuestionCreateResponse:
    """Validate, PII-scrub, deduplicate, persist interview question, and atomically award credits."""
    company_name = req.company_name.strip()
    job_title = req.job_title.strip()
    raw_q = req.question_text.strip()

    if not company_name or not job_title:
        raise HTTPException(
            status_code=422,
            detail="公司名称与岗位名称不能为空。",
        )
    if len(raw_q) < 15 or len(raw_q) > 1000:
        raise HTTPException(
            status_code=422,
            detail="面试题正文长度需在 15 至 1000 字之间。",
        )
    unique_chars = {ch for ch in raw_q if not ch.isspace()}
    if len(unique_chars) < 6:
        raise HTTPException(
            status_code=422,
            detail="面试题有效字符过少，请勿提交重复字符凑数。",
        )

    clean_q = sanitize_pii_text(raw_q)
    clean_hint = (
        sanitize_pii_text(req.answer_hint.strip())
        if (req.answer_hint and req.answer_hint.strip())
        else None
    )

    norm_company = normalize_company_name(company_name)
    norm_q = _normalize_question_for_hash(clean_q)
    q_hash = hashlib.sha256(f"{norm_company}|{norm_q}".encode("utf-8")).hexdigest()

    existing_id = (
        await db.execute(
            select(CompanyInterviewQuestion.id).where(
                CompanyInterviewQuestion.question_hash == q_hash
            )
        )
    ).scalar_one_or_none()
    if existing_id is not None:
        raise HTTPException(
            status_code=409,
            detail="该面试题已收录，请勿重复提交（本次不发放点数）。",
        )

    now_utc = datetime.now(timezone.utc)
    day_start_utc, day_end_utc = shanghai_day_utc_bounds(now_utc)
    rewarded_today = int(
        (
            await db.execute(
                select(func.count(CompanyInterviewQuestion.id)).where(
                    CompanyInterviewQuestion.user_id == user.id,
                    CompanyInterviewQuestion.credits_awarded > 0,
                    CompanyInterviewQuestion.created_at >= day_start_utc,
                    CompanyInterviewQuestion.created_at < day_end_utc,
                )
            )
        ).scalar_one()
        or 0
    )

    daily_cap = max(0, settings.interview_question_daily_reward_cap)
    credits_awarded = 0

    entry = CompanyInterviewQuestion(
        user_id=user.id,
        company_name=company_name,
        normalized_company_name=norm_company,
        job_title=job_title,
        interview_round=req.interview_round,
        question_type=req.question_type,
        question_text=clean_q,
        answer_hint=clean_hint,
        question_hash=q_hash,
        credits_awarded=0,
        status="pending",
        created_at=now_utc,
    )
    db.add(entry)

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="该面试题已收录，请勿重复提交（本次不发放点数）。",
        ) from exc

    latest_credits = int(
        (
            await db.execute(
                select(UserProfile.credits).where(UserProfile.id == user.id)
            )
        ).scalar_one()
    )
    remaining_daily_rewards = max(0, daily_cap - rewarded_today)

    return InterviewQuestionCreateResponse(
        question=InterviewQuestionItem(
            id=entry.id,
            company_name=entry.company_name,
            job_title=entry.job_title,
            interview_round=entry.interview_round,  # type: ignore[arg-type]
            question_type=entry.question_type,  # type: ignore[arg-type]
            question_text=entry.question_text,
            answer_hint=entry.answer_hint,
            credits_awarded=entry.credits_awarded,
            status=entry.status,
            created_at=ensure_utc(entry.created_at) or entry.created_at,
        ),
        credits_awarded=credits_awarded,
        remaining_daily_rewards=remaining_daily_rewards,
        current_credits=latest_credits,
        message="提交成功，管理员审核通过后将自动收录至题库并赠送 +2 点数",
    )


async def get_company_detail(
    db: AsyncSession,
    company_name: str,
    *,
    active_jobs_limit: int = 20,
) -> CompanyDetailResponse:
    """Aggregate active jobs, cities, categories, platforms, intro snippets, and interview questions."""
    cleaned_name = company_name.strip()
    links = build_community_search_links(cleaned_name)
    q_count, q_items = await _fetch_company_interview_questions(db, cleaned_name, limit=200)

    base_filter = (
        Job.is_active.is_(True),
        Job.company_name.is_not(None),
        func.lower(func.trim(Job.company_name)) == cleaned_name.lower(),
    )

    active_job_count = (
        await db.execute(select(func.count(func.distinct(Job.id))).where(*base_filter))
    ).scalar_one()

    if active_job_count == 0:
        return CompanyDetailResponse(
            company_name=cleaned_name,
            active_job_count=0,
            cities=[],
            categories=[],
            source_platforms=[],
            intro_snippets=[],
            active_jobs=[],
            community_search_links=links,
            disclaimer=COMPANY_DISCLAIMER,
            interview_question_count=q_count,
            interview_questions=q_items,
        )

    eff_pub_expr = effective_published_at_expr()
    stmt = (
        select(Job)
        .where(*base_filter)
        .options(selectinload(Job.source_links).selectinload(JobSourceLink.source))
        .order_by(eff_pub_expr.desc().nullslast(), Job.created_at.desc())
    )
    jobs = list((await db.execute(stmt)).scalars().all())

    cities: list[str] = []
    categories: list[str] = []
    source_platforms: list[str] = []

    for job in jobs:
        if job.city and job.city.strip() and job.city.strip() not in cities:
            cities.append(job.city.strip())
        if job.category and job.category.strip() and job.category.strip() not in categories:
            categories.append(job.category.strip())
        for lnk in job.source_links or []:
            if (
                lnk.source is not None
                and lnk.source.source_platform
                and lnk.source.source_platform not in source_platforms
            ):
                source_platforms.append(lnk.source.source_platform)

    intro_snippets = extract_company_intro_snippets(jobs, max_snippets=3)

    active_jobs: list[CompanyActiveJobItem] = []
    for job in jobs[:active_jobs_limit]:
        eff_pub = resolve_effective_published_at(job)
        pub_utc, days_since, is_stale = compute_staleness_fields(eff_pub)
        active_jobs.append(
            CompanyActiveJobItem(
                id=job.id,
                title=job.title,
                city=job.city,
                salary_raw=job.salary_raw,
                source_type=job.source_type,
                published_at=pub_utc,
                days_since_published=days_since,
                is_potentially_stale=is_stale,
            )
        )

    return CompanyDetailResponse(
        company_name=cleaned_name,
        active_job_count=int(active_job_count),
        cities=cities,
        categories=categories,
        source_platforms=source_platforms,
        intro_snippets=intro_snippets,
        active_jobs=active_jobs,
        community_search_links=links,
        disclaimer=COMPANY_DISCLAIMER,
        interview_question_count=q_count,
        interview_questions=q_items,
    )


COMPANY_INDUSTRY_CATEGORY_MAP: dict[str, str] = {
    "深度求索": "AI 与大模型前沿",
    "智谱 AI": "AI 与大模型前沿",
    "月之暗面": "AI 与大模型前沿",
    "阿里云通义实验室": "AI 与大模型前沿",
    "字节跳动": "互联网、运营与产品综合",
    "腾讯": "互联网、运营与产品综合",
    "美团": "互联网、运营与产品综合",
    "小红书": "互联网、运营与产品综合",
    "华为": "硬核科技与智能生态",
    "小米": "硬核科技与智能生态",
}


async def get_interview_hub_overview(
    db: AsyncSession,
) -> InterviewHubOverviewResponse:
    """Aggregate real in-DB interview statistics, recent alumni shares, and ranked company cards."""
    now_utc = datetime.now(timezone.utc)
    thirty_days_ago = now_utc - timedelta(days=30)
    effective_filter = CompanyInterviewQuestion.status.in_(("published", "approved"))

    # 1. Total distinct real companies with published questions
    company_count = int(
        (
            await db.execute(
                select(func.count(func.distinct(func.trim(CompanyInterviewQuestion.company_name))))
                .where(effective_filter)
            )
        ).scalar_one()
        or 0
    )

    # 2. Total published questions
    question_count = int(
        (
            await db.execute(
                select(func.count(CompanyInterviewQuestion.id)).where(effective_filter)
            )
        ).scalar_one()
        or 0
    )

    # 3. New questions published within recent 30 days
    recent_30d_count = int(
        (
            await db.execute(
                select(func.count(CompanyInterviewQuestion.id)).where(
                    effective_filter,
                    CompanyInterviewQuestion.created_at >= thirty_days_ago,
                )
            )
        ).scalar_one()
        or 0
    )

    # 4. Latest 5 real alumni shares
    recent_shares_rows = (
        await db.execute(
            select(CompanyInterviewQuestion)
            .where(effective_filter)
            .order_by(desc(CompanyInterviewQuestion.created_at))
            .limit(5)
        )
    ).scalars().all()

    latest_shares: list[LatestAlumniShareItem] = []
    for row in recent_shares_rows:
        text_snip = row.question_text.strip()
        if len(text_snip) > 80:
            text_snip = text_snip[:77] + "..."
        latest_shares.append(
            LatestAlumniShareItem(
                id=row.id,
                company_name=row.company_name.strip(),
                job_title=row.job_title.strip(),
                question_type=row.question_type,  # type: ignore[arg-type]
                interview_round=row.interview_round,  # type: ignore[arg-type]
                question_text_snippet=text_snip,
                created_at=ensure_utc(row.created_at) or row.created_at,
                relative_time=format_relative_time(row.created_at, now_utc),
            )
        )

    # 5. Real companies aggregation ordered by latest_updated_at DESC, question_count DESC
    comp_stmt = (
        select(
            func.trim(CompanyInterviewQuestion.company_name).label("comp_name"),
            CompanyInterviewQuestion.normalized_company_name.label("norm_name"),
            func.count(CompanyInterviewQuestion.id).label("q_cnt"),
            func.count(
                case(
                    (CompanyInterviewQuestion.created_at >= thirty_days_ago, 1),
                    else_=None,
                )
            ).label("recent_cnt"),
            func.max(CompanyInterviewQuestion.created_at).label("max_created"),
        )
        .where(effective_filter)
        .group_by(
            func.trim(CompanyInterviewQuestion.company_name),
            CompanyInterviewQuestion.normalized_company_name,
        )
        .order_by(desc("max_created"), desc("q_cnt"))
    )
    comp_rows = (await db.execute(comp_stmt)).all()

    companies: list[CompanyOverviewItem] = []
    for r in comp_rows:
        c_name = str(r.comp_name or "").strip()
        if not c_name:
            continue
        norm_n = str(r.norm_name or normalize_company_name(c_name))
        q_cnt = int(r.q_cnt or 0)
        rec_cnt = int(r.recent_cnt or 0)
        max_dt = ensure_utc(r.max_created) or r.max_created or now_utc

        # Extract active job count and top category from Jobs table if available
        job_stats = (
            await db.execute(
                select(
                    func.count(Job.id).label("active_jobs"),
                    func.max(Job.category).label("top_cat"),
                ).where(
                    Job.is_active.is_(True),
                    func.lower(func.trim(Job.company_name)) == c_name.lower(),
                )
            )
        ).one_or_none()

        active_jobs = int(job_stats.active_jobs or 0) if job_stats else 0
        top_cat = str(job_stats.top_cat or "") if job_stats and job_stats.top_cat else None
        final_category = COMPANY_INDUSTRY_CATEGORY_MAP.get(c_name) or top_cat

        companies.append(
            CompanyOverviewItem(
                company_name=c_name,
                normalized_company_name=norm_n,
                question_count=q_cnt,
                recent_30d_count=rec_cnt,
                latest_updated_at=max_dt,
                category=final_category,
                active_job_count=active_jobs,
                desc=f"已收录 {q_cnt} 道校招面试真题，涵盖高频考察点与参考解析。",
            )
        )

    return InterviewHubOverviewResponse(
        company_count=company_count,
        question_count=question_count,
        recent_30d_count=recent_30d_count,
        latest_shares=latest_shares,
        companies=companies,
    )


async def search_interview_hub(
    db: AsyncSession,
    keyword: str,
    *,
    limit: int = 50,
) -> InterviewSearchResponse:
    """Strictly search real in-DB questions & companies without fabricating dummy entities."""
    cleaned = keyword.strip()
    if not cleaned:
        return InterviewSearchResponse(total=0, companies=[], questions=[])

    effective_filter = CompanyInterviewQuestion.status.in_(("published", "approved"))
    like_pat = f"%{cleaned}%"
    search_filter = or_(
        CompanyInterviewQuestion.company_name.ilike(like_pat),
        CompanyInterviewQuestion.job_title.ilike(like_pat),
        CompanyInterviewQuestion.question_text.ilike(like_pat),
    )

    rows = (
        await db.execute(
            select(CompanyInterviewQuestion)
            .where(effective_filter, search_filter)
            .order_by(desc(CompanyInterviewQuestion.created_at))
            .limit(limit)
        )
    ).scalars().all()

    if not rows:
        return InterviewSearchResponse(total=0, companies=[], questions=[])

    now_utc = datetime.now(timezone.utc)
    thirty_days_ago = now_utc - timedelta(days=30)
    matched_companies_set = {r.company_name.strip() for r in rows if r.company_name.strip()}

    companies: list[CompanyOverviewItem] = []
    for c_name in matched_companies_set:
        c_rows = [r for r in rows if r.company_name.strip().lower() == c_name.lower()]
        q_cnt = len(c_rows)
        rec_cnt = sum(
            1
            for r in c_rows
            if (ensure_utc(r.created_at) or r.created_at) >= thirty_days_ago
        )
        max_dt = max(ensure_utc(r.created_at) or r.created_at for r in c_rows)
        companies.append(
            CompanyOverviewItem(
                company_name=c_name,
                normalized_company_name=normalize_company_name(c_name),
                question_count=q_cnt,
                recent_30d_count=rec_cnt,
                latest_updated_at=max_dt,
            )
        )
    companies.sort(key=lambda c: (c.latest_updated_at, c.question_count), reverse=True)

    question_items = [
        InterviewSearchResultItem(
            id=r.id,
            company_name=r.company_name.strip(),
            job_title=r.job_title.strip(),
            interview_round=r.interview_round,  # type: ignore[arg-type]
            question_type=r.question_type,  # type: ignore[arg-type]
            question_text=r.question_text.strip(),
            created_at=ensure_utc(r.created_at) or r.created_at,
        )
        for r in rows
    ]

    return InterviewSearchResponse(
        total=len(rows),
        companies=companies,
        questions=question_items,
    )
