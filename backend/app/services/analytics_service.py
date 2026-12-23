"""Lightweight analytics tracking, debounce deduplication, & UTC+8 overview aggregation."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.meta import _load_source_labels, _load_taxonomy_categories
from backend.app.core.auth import shanghai_today
from backend.app.models.analytics import AIUsageEvent, PageViewEvent
from backend.app.models.job import Job, JobSource, JobSourceLink
from backend.app.models.user import User
from backend.app.schemas.analytics import (
    AdminAnalyticsOverviewResponse,
    AIFeatureKey,
    AIFeatureTotalItem,
    AnalyticsKpiSummary,
    DailyAIBreakdown,
    DailyGrowthAndAIPoint,
    DailyTrafficPoint,
    JobPoolCategoryItem,
    JobPoolSourceItem,
    JobPoolSummary,
    TopPageItem,
)

logger = logging.getLogger("jobpilot.analytics")

AI_FEATURE_ORDER: tuple[AIFeatureKey, ...] = (
    "resume_parse",
    "job_match",
    "copilot_chat",
    "mock_interview",
)

AI_FEATURE_LABELS: dict[AIFeatureKey, str] = {
    "resume_parse": "简历解析",
    "job_match": "岗位匹配诊断",
    "copilot_chat": "AI 副驾驶对话",
    "mock_interview": "模拟面试追问",
}

# Note: intentionally do NOT match FastAPI TestClient's default `testclient` User-Agent.
_BOT_UA_RE = re.compile(
    r"(bot|spider|crawler|headless|slurp|bingpreview|lighthouse|pingdom|curl/|python-requests|httpx|scrapy|playwright|puppeteer|selenium)",
    re.IGNORECASE,
)


_UUID_SEG_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_NUMERIC_SEG_RE = re.compile(r"^\d+$")
_HEX_TOKEN_SEG_RE = re.compile(r"^[0-9a-fA-F]{16,}$")

_DETAIL_ROUTE_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("/jobs/", "/jobs/:id"),
    ("/interviews/", "/interviews/:id"),
    ("/companies/", "/companies/:name"),
    ("/resume/", "/resume/:id"),
    ("/resumes/", "/resume/:id"),
)


def normalize_track_path(raw_path: str) -> str:
    """Normalize URL pathname for aggregation and collapse dynamic detail segments."""
    path = (raw_path or "").strip()
    if "?" in path:
        path = path.split("?", 1)[0]
    if "#" in path:
        path = path.split("#", 1)[0]
    if not path:
        return "/"
    path = re.sub(r"/{2,}", "/", path)
    if not path.startswith("/"):
        path = f"/{path}"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    lower_path = path.lower()
    for prefix, template in _DETAIL_ROUTE_TEMPLATES:
        if lower_path.startswith(prefix) and len(path) > len(prefix):
            return template

    # Generic dynamic segment collapse for any other route (UUID / integer / long hex ID)
    segments = path.split("/")
    collapsed = [
        ":id"
        if seg
        and (
            _UUID_SEG_RE.match(seg)
            or _NUMERIC_SEG_RE.match(seg)
            or _HEX_TOKEN_SEG_RE.match(seg)
        )
        else seg
        for seg in segments
    ]
    return "/".join(collapsed)[:255] or "/"


def is_ignored_path(path: str) -> bool:
    """Exclude admin console and API paths from user-facing traffic metrics."""
    normalized = normalize_track_path(path).lower()
    if normalized == "/admin" or normalized.startswith("/admin/"):
        return True
    if normalized == "/api" or normalized.startswith("/api/"):
        return True
    return False


def is_bot_user_agent(user_agent: str | None) -> bool:
    if not user_agent:
        return False
    return bool(_BOT_UA_RE.search(user_agent))


class PageViewDeduplicator:
    """In-memory bounded 5-second debounce cache keyed by `(visitor_id, path)`."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 5.0,
        maxsize: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.maxsize = int(maxsize)
        self._clock = clock
        self._entries: OrderedDict[tuple[str, str], float] = OrderedDict()

    def allow(self, visitor_id: str, path: str) -> bool:
        now = self._clock()
        cutoff = now - self.ttl_seconds
        # Evict expired oldest entries
        while self._entries:
            oldest_key, oldest_ts = next(iter(self._entries.items()))
            if oldest_ts <= cutoff:
                self._entries.popitem(last=False)
            else:
                break

        key = (visitor_id, path)
        last_ts = self._entries.get(key)
        if last_ts is not None and (now - last_ts) < self.ttl_seconds:
            return False

        self._entries[key] = now
        self._entries.move_to_end(key)
        while len(self._entries) > self.maxsize:
            self._entries.popitem(last=False)
        return True

    def clear(self) -> None:
        self._entries.clear()


_pageview_deduplicator = PageViewDeduplicator()


def get_pageview_deduplicator() -> PageViewDeduplicator:
    return _pageview_deduplicator


def _coerce_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def record_ai_usage_safe(
    db: AsyncSession,
    *,
    user_id: uuid.UUID | None,
    feature: str,
    status: Literal["success", "error"],
    latency_ms: int | None = None,
    action_detail: str | None = None,
    now_utc: datetime | None = None,
) -> None:
    """Best-effort AI usage telemetry writer; NEVER raises into primary business flows."""
    try:
        event_date = shanghai_today(now_utc)
        norm_feature = feature if feature in AI_FEATURE_LABELS else "copilot_chat"
        db.add(
            AIUsageEvent(
                event_date=event_date,
                user_id=user_id,
                feature=norm_feature,
                action_detail=(action_detail[:64] if action_detail else None),
                status="success" if status == "success" else "error",
                latency_ms=(max(0, int(latency_ms)) if latency_ms is not None else None),
            )
        )
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to record AI usage event (feature=%s status=%s): %s",
            feature,
            status,
            type(exc).__name__,
        )
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass


async def build_admin_analytics_overview(
    db: AsyncSession,
    *,
    days: int = 14,
    now_utc: datetime | None = None,
) -> AdminAnalyticsOverviewResponse:
    """Aggregate PV/UV, user growth, AI usage, and job pool health in UTC+8 calendar days."""
    eff_now = _coerce_utc(now_utc) or datetime.now(timezone.utc)
    today_sh = shanghai_today(eff_now)
    yesterday_sh = today_sh - timedelta(days=1)
    last_7d_start = today_sh - timedelta(days=6)
    window_start = today_sh - timedelta(days=days - 1)
    query_start = min(window_start, yesterday_sh, last_7d_start)

    date_keys: list[date] = [
        window_start + timedelta(days=offset) for offset in range(days)
    ]

    # ------------------------------------------------------------------
    # 1. Anonymous/authenticated page views (PV / UV / Top 8 pages)
    # ------------------------------------------------------------------
    pv_rows = (
        await db.execute(
            select(
                PageViewEvent.event_date,
                PageViewEvent.visitor_id,
                PageViewEvent.user_id,
                PageViewEvent.path,
            ).where(
                PageViewEvent.event_date >= query_start,
                PageViewEvent.event_date <= today_sh,
            )
        )
    ).all()

    daily_pv: dict[date, int] = {d: 0 for d in date_keys}
    daily_uv_sets: dict[date, set[str]] = {d: set() for d in date_keys}
    today_pv = 0
    yesterday_pv = 0
    today_uv_set: set[str] = set()
    yesterday_uv_set: set[str] = set()
    active_users_7d: set[uuid.UUID] = set()

    page_pv: dict[str, int] = {}
    page_uv_sets: dict[str, set[str]] = {}

    for ev_date, visitor_id, uid, path in pv_rows:
        if ev_date == today_sh:
            today_pv += 1
            today_uv_set.add(visitor_id)
        elif ev_date == yesterday_sh:
            yesterday_pv += 1
            yesterday_uv_set.add(visitor_id)

        if uid is not None and last_7d_start <= ev_date <= today_sh:
            active_users_7d.add(uid)

        if window_start <= ev_date <= today_sh:
            daily_pv[ev_date] = daily_pv.get(ev_date, 0) + 1
            daily_uv_sets.setdefault(ev_date, set()).add(visitor_id)
            norm_path = normalize_track_path(path or "/")
            page_pv[norm_path] = page_pv.get(norm_path, 0) + 1
            page_uv_sets.setdefault(norm_path, set()).add(visitor_id)

    daily_traffic = [
        DailyTrafficPoint(
            date=d.isoformat(),
            pv=daily_pv.get(d, 0),
            uv=len(daily_uv_sets.get(d, set())),
        )
        for d in date_keys
    ]
    top_pages = [
        TopPageItem(
            path=p,
            pv=cnt,
            uv=len(page_uv_sets.get(p, set())),
        )
        for p, cnt in sorted(page_pv.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    ]

    # ------------------------------------------------------------------
    # 2. User registrations (directly from `users.created_at` in UTC+8)
    # ------------------------------------------------------------------
    user_rows = (await db.execute(select(User.id, User.created_at))).all()
    total_users = len(user_rows)
    daily_new_users: dict[date, int] = {d: 0 for d in date_keys}
    today_new_users = 0
    for uid, created_at in user_rows:
        if created_at is None:
            continue
        reg_day = shanghai_today(created_at)
        if reg_day == today_sh:
            today_new_users += 1
        if last_7d_start <= reg_day <= today_sh:
            active_users_7d.add(uid)
        if window_start <= reg_day <= today_sh:
            daily_new_users[reg_day] = daily_new_users.get(reg_day, 0) + 1

    # ------------------------------------------------------------------
    # 3. AI core feature usage (zero-filled daily series & feature stats)
    # ------------------------------------------------------------------
    ai_rows = (
        await db.execute(
            select(
                AIUsageEvent.event_date,
                AIUsageEvent.user_id,
                AIUsageEvent.feature,
                AIUsageEvent.status,
                AIUsageEvent.latency_ms,
            ).where(
                AIUsageEvent.event_date >= query_start,
                AIUsageEvent.event_date <= today_sh,
            )
        )
    ).all()

    daily_ai_total: dict[date, int] = {d: 0 for d in date_keys}
    daily_ai_break: dict[date, dict[str, int]] = {
        d: {k: 0 for k in AI_FEATURE_ORDER} for d in date_keys
    }
    today_ai_calls = 0
    ai_calls_7d = 0
    period_ai_calls = 0

    feat_total: dict[AIFeatureKey, int] = {k: 0 for k in AI_FEATURE_ORDER}
    feat_ok: dict[AIFeatureKey, int] = {k: 0 for k in AI_FEATURE_ORDER}
    feat_err: dict[AIFeatureKey, int] = {k: 0 for k in AI_FEATURE_ORDER}
    feat_latencies: dict[AIFeatureKey, list[int]] = {k: [] for k in AI_FEATURE_ORDER}

    for ev_date, uid, feature, status, latency_ms in ai_rows:
        norm_feat: AIFeatureKey = (
            feature if feature in AI_FEATURE_LABELS else "copilot_chat"  # type: ignore[assignment]
        )
        if ev_date == today_sh:
            today_ai_calls += 1
        if last_7d_start <= ev_date <= today_sh:
            ai_calls_7d += 1
            if uid is not None:
                active_users_7d.add(uid)
        if window_start <= ev_date <= today_sh:
            period_ai_calls += 1
            daily_ai_total[ev_date] = daily_ai_total.get(ev_date, 0) + 1
            daily_ai_break[ev_date][norm_feat] = (
                daily_ai_break[ev_date].get(norm_feat, 0) + 1
            )
            feat_total[norm_feat] += 1
            if status == "success":
                feat_ok[norm_feat] += 1
            else:
                feat_err[norm_feat] += 1
            if latency_ms is not None and latency_ms >= 0:
                feat_latencies[norm_feat].append(int(latency_ms))

    daily_growth_and_ai = [
        DailyGrowthAndAIPoint(
            date=d.isoformat(),
            new_users=daily_new_users.get(d, 0),
            ai_calls=daily_ai_total.get(d, 0),
            ai_breakdown=DailyAIBreakdown(**daily_ai_break[d]),
        )
        for d in date_keys
    ]

    ai_feature_totals: list[AIFeatureTotalItem] = []
    for k in AI_FEATURE_ORDER:
        tot = feat_total[k]
        ok = feat_ok[k]
        err = feat_err[k]
        rate = round((ok / tot) * 100.0, 1) if tot > 0 else 0.0
        lats = feat_latencies[k]
        avg_lat = round(sum(lats) / len(lats)) if lats else None
        ai_feature_totals.append(
            AIFeatureTotalItem(
                feature=k,
                label=AI_FEATURE_LABELS[k],
                total_calls=tot,
                success_calls=ok,
                error_calls=err,
                success_rate=rate,
                avg_latency_ms=avg_lat,
            )
        )

    # ------------------------------------------------------------------
    # 4. Job pool health (`COUNT(DISTINCT jobs.id)` prevents M:N inflation)
    # ------------------------------------------------------------------
    active_jobs_count = int(
        (
            await db.execute(
                select(func.count(func.distinct(Job.id))).where(Job.is_active.is_(True))
            )
        ).scalar_one()
        or 0
    )

    source_rows = (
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

    source_labels = _load_source_labels()
    by_source = [
        JobPoolSourceItem(
            source_platform=str(platform),
            display_name=source_labels.get(str(platform), str(platform)),
            active_jobs=int(cnt),
        )
        for platform, cnt in sorted(source_rows, key=lambda r: (-int(r[1]), str(r[0])))
    ]

    cat_rows = (
        await db.execute(
            select(
                Job.category,
                func.count(func.distinct(Job.id)).label("job_count"),
            )
            .where(Job.is_active.is_(True))
            .group_by(Job.category)
        )
    ).all()
    ordered_cats, alias_to_code = _load_taxonomy_categories()
    cat_label_map = {code: label for code, label in ordered_cats}
    cat_counts: dict[str, int] = {}
    for raw_cat, cnt in cat_rows:
        raw_str = str(raw_cat or "").strip()
        if not raw_str:
            norm_code = "uncategorized"
        else:
            norm_code = alias_to_code.get(raw_str.lower(), raw_str)
        cat_counts[norm_code] = cat_counts.get(norm_code, 0) + int(cnt)

    by_category = [
        JobPoolCategoryItem(
            category=code,
            label=("未分类" if code == "uncategorized" else cat_label_map.get(code, code)),
            active_jobs=cnt,
        )
        for code, cnt in sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    enabled_sources_count = len(by_source)

    return AdminAnalyticsOverviewResponse(
        days=days,
        timezone="Asia/Shanghai",
        generated_at=eff_now,
        kpis=AnalyticsKpiSummary(
            today_pv=today_pv,
            yesterday_pv=yesterday_pv,
            today_uv=len(today_uv_set),
            yesterday_uv=len(yesterday_uv_set),
            total_users=total_users,
            today_new_users=today_new_users,
            active_users_7d=len(active_users_7d),
            today_ai_calls=today_ai_calls,
            ai_calls_7d=ai_calls_7d,
            period_ai_calls=period_ai_calls,
            active_jobs_count=active_jobs_count,
            enabled_sources_count=enabled_sources_count,
        ),
        daily_traffic=daily_traffic,
        daily_growth_and_ai=daily_growth_and_ai,
        top_pages=top_pages,
        ai_feature_totals=ai_feature_totals,
        job_pool_summary=JobPoolSummary(
            total_active_jobs=active_jobs_count,
            enabled_sources_count=enabled_sources_count,
            by_source=by_source,
            by_category=by_category,
        ),
    )
