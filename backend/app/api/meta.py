"""System metadata and source sync waterline endpoints."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.job import Job, JobSource, JobSourceLink, SourceCheckpoint
from backend.app.schemas.meta import (
    CategoryWaterlineItem,
    CreditsPolicyResponse,
    CreditsPolicyRule,
    SourceWaterlineItem,
    SourceWaterlineResponse,
)

router = APIRouter(prefix="/api/meta", tags=["meta"])

REPO_ROOT = Path(__file__).resolve().parents[3]
SOURCE_WEIGHTS_PATH = REPO_ROOT / "config" / "source_weights.json"
SKILL_TAXONOMY_PATH = REPO_ROOT / "config" / "skill_taxonomy.json"


def _config_version(path: Path) -> tuple[int, int, int, int]:
    # Detect in-place edits and atomic replacements without caching failed reads.
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


@lru_cache(maxsize=1)
def _source_labels(path: Path, _version: tuple[int, ...]) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in (data.get("source_labels") or {}).items()}


def _load_source_labels() -> dict[str, str]:
    try:
        return _source_labels(SOURCE_WEIGHTS_PATH, _config_version(SOURCE_WEIGHTS_PATH))
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


@lru_cache(maxsize=1)
def _taxonomy_categories(
    path: Path, _version: tuple[int, ...],
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    ordered: list[tuple[str, str]] = []
    alias_to_code: dict[str, str] = {}
    for cat in data.get("categories") or []:
        code = str(cat.get("code") or "").strip()
        label = str(cat.get("label") or code).strip()
        if not code:
            continue
        ordered.append((code, label))
        alias_to_code[code.lower()] = code
        for alias in cat.get("aliases") or []:
            alias_to_code[str(alias).strip().lower()] = code
    return ordered, alias_to_code


def _load_taxonomy_categories() -> tuple[list[tuple[str, str]], dict[str, str]]:
    try:
        return _taxonomy_categories(SKILL_TAXONOMY_PATH, _config_version(SKILL_TAXONOMY_PATH))
    except (OSError, ValueError, TypeError, AttributeError):
        return [], {}


@router.get("/waterline", response_model=SourceWaterlineResponse)
async def get_source_waterline(
    db: AsyncSession = Depends(get_db_session),
) -> SourceWaterlineResponse:
    """Return channel sync waterlines, distinct active job counts, and dynamic categories.

    Anti-inflation rule: ALL job counts involving joins across `job_source_links` or
    `job_skills` MUST use `COUNT(DISTINCT jobs.id)`.
    """
    per_platform_rows = (
        await db.execute(
            select(
                JobSource.source_platform,
                func.count(func.distinct(Job.id)).label("job_count"),
            )
            .select_from(Job)
            .join(JobSourceLink, JobSourceLink.job_id == Job.id)
            .join(JobSource, JobSource.id == JobSourceLink.source_id)
            .where(Job.is_active.is_(True))
            .group_by(JobSource.source_platform)
        )
    ).all()
    count_by_platform: dict[str, int] = {
        str(platform): int(cnt) for platform, cnt in per_platform_rows
    }

    checkpoints = (
        await db.execute(
            select(
                SourceCheckpoint.source_name,
                SourceCheckpoint.channel,
                SourceCheckpoint.endpoint_url,
                SourceCheckpoint.last_success_at,
                SourceCheckpoint.last_run_at,
                SourceCheckpoint.last_published_at,
                SourceCheckpoint.last_status,
            ).order_by(SourceCheckpoint.source_name.asc(), SourceCheckpoint.channel.asc())
        )
    ).all()

    labels = _load_source_labels()
    sources: list[SourceWaterlineItem] = []
    seen_platforms: set[str] = set()
    for cp in checkpoints:
        seen_platforms.add(cp.source_name)
        sources.append(
            SourceWaterlineItem(
                source_name=cp.source_name,
                display_name=labels.get(cp.source_name, cp.source_name),
                channel=cp.channel,
                endpoint_url=cp.endpoint_url,
                last_success_at=cp.last_success_at,
                last_run_at=cp.last_run_at,
                last_published_at=cp.last_published_at,
                last_status=cp.last_status,
                active_job_count=count_by_platform.get(cp.source_name, 0),
            )
        )

    # Include active platforms present in job_sources even if no checkpoint row exists yet
    for platform, cnt in sorted(count_by_platform.items()):
        if platform in seen_platforms:
            continue
        sources.append(
            SourceWaterlineItem(
                source_name=platform,
                display_name=labels.get(platform, platform),
                channel="default",
                endpoint_url="",
                active_job_count=cnt,
            )
        )

    # Dynamic all-major category breakdown (folding legacy CS/general codes cleanly)
    cat_order, alias_to_code = _load_taxonomy_categories()
    cat_rows = (
        await db.execute(
            select(Job.category, func.count())
            .where(Job.is_active.is_(True))
            .group_by(Job.category)
        )
    ).all()
    cat_counts: dict[str, int] = {}
    for raw_cat, cnt in cat_rows:
        raw_str = str(raw_cat or "").strip()
        if not raw_str:
            cat_counts["uncategorized"] = cat_counts.get("uncategorized", 0) + int(cnt)
            continue
        mapped = alias_to_code.get(raw_str.lower(), raw_str)
        cat_counts[mapped] = cat_counts.get(mapped, 0) + int(cnt)

    categories = [
        CategoryWaterlineItem(
            code=code,
            label=label,
            active_job_count=cat_counts.get(code, 0),
        )
        for code, label in cat_order
    ]
    known_codes = {code for code, _ in cat_order}
    for extra_code, extra_cnt in sorted(cat_counts.items()):
        if extra_code in known_codes or extra_cnt <= 0:
            continue
        categories.append(
            CategoryWaterlineItem(
                code=extra_code,
                label="未分类" if extra_code == "uncategorized" else extra_code,
                active_job_count=extra_cnt,
            )
        )

    return SourceWaterlineResponse(
        # Every active job belongs to one group, including NULL and unlinked jobs.
        total_active_jobs=sum(cat_counts.values()),
        sources=sources,
        categories=categories,
        generated_at=datetime.now(timezone.utc),
    )


@router.get("/credits-policy", response_model=CreditsPolicyResponse)
async def get_credits_policy(
    settings: Settings = Depends(get_settings),
) -> CreditsPolicyResponse:
    """Public single-source-of-truth credits & pricing policy for registration and dialogs."""
    return CreditsPolicyResponse(
        initial_credits=int(settings.initial_user_credits),
        free_daily_advanced_quota=max(0, int(settings.free_daily_advanced_quota)),
        feedback_reward_credits=5,
        interview_reward_credits=int(settings.interview_question_reward_credits),
        rules=[
            CreditsPolicyRule(
                key="browse_recommend_highlight",
                label="岗位浏览、智能推荐排序与匹配亮点高亮",
                cost_credits=0,
                unit="免费",
            ),
            CreditsPolicyRule(
                key="copilot_qa",
                label="AI 副驾驶问答 / 对话搜岗 / 短板建议",
                cost_credits=1,
                unit="1 点/次",
            ),
            CreditsPolicyRule(
                key="job_diagnose",
                label="单岗深度诊断 / STAR 答题框架",
                cost_credits=1,
                unit="1 点/次",
            ),
            CreditsPolicyRule(
                key="mock_interview",
                label="模拟面试追问（整场 3 轮）",
                cost_credits=1,
                unit="1 点/场",
            ),
            CreditsPolicyRule(
                key="cover_letter",
                label="HR 自荐邮件生成",
                cost_credits=1,
                unit="1 点/次",
                free_daily_trial_eligible=True,
            ),
            CreditsPolicyRule(
                key="tailor_resume_sprint",
                label="定向简历改写 / 面试突击包",
                cost_credits=2,
                unit="2 点/次",
                free_daily_trial_eligible=True,
            ),
        ],
    )
