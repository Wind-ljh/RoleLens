"""Shared effective publish-time resolution and Asia/Shanghai staleness helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import DateTime, func, select

from backend.app.models.job import Job, JobSource, JobSourceLink

ASIA_SHANGHAI_TZ = timezone(timedelta(hours=8))
STALE_THRESHOLD_DAYS = 30


def ensure_utc(dt: datetime | None) -> datetime | None:
    """Normalize a datetime (including naive UTC from SQLite) to UTC aware."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def effective_published_at_expr():
    """SQL scalar expression returning latest linked source published_at or Job.published_at.

    Uses a correlated scalar subquery so filtering or ordering by effective publish time
    never duplicates Job rows or inflates M:N counts.
    """
    max_source_pub = (
        select(func.max(JobSource.published_at))
        .join(JobSourceLink, JobSourceLink.source_id == JobSource.id)
        .where(JobSourceLink.job_id == Job.id)
        .correlate(Job)
        .scalar_subquery()
    )
    return func.coalesce(max_source_pub, Job.published_at, type_=DateTime(timezone=True))


def resolve_effective_published_at(job: Job) -> datetime | None:
    """Resolve effective latest UTC published_at from eager-loaded sources or Job fallback."""
    source_timestamps: list[datetime] = []
    for lnk in job.source_links or []:
        if lnk.source is not None and lnk.source.published_at is not None:
            ts = ensure_utc(lnk.source.published_at)
            if ts is not None:
                source_timestamps.append(ts)
    if source_timestamps:
        return max(source_timestamps)
    return ensure_utc(job.published_at)


def compute_staleness_fields(
    published_at: datetime | None,
    *,
    now_utc: datetime | None = None,
) -> tuple[datetime | None, int | None, bool]:
    """Return `(published_at_utc, days_since_published, is_potentially_stale)`.

    Calendar day difference is computed in Asia/Shanghai (UTC+8) to align with
    `worker/pipelines/quality.py`.
    """
    pub_utc = ensure_utc(published_at)
    if pub_utc is None:
        return None, None, False
    now = ensure_utc(now_utc) or datetime.now(timezone.utc)
    pub_sh = pub_utc.astimezone(ASIA_SHANGHAI_TZ)
    now_sh = now.astimezone(ASIA_SHANGHAI_TZ)
    days_since = max(0, (now_sh.date() - pub_sh.date()).days)
    is_stale = days_since > STALE_THRESHOLD_DAYS
    return pub_utc, days_since, is_stale


def utc_cutoff_for_days(
    published_within_days: int,
    *,
    now_utc: datetime | None = None,
) -> datetime:
    """Compute UTC lower bound `now_utc - timedelta(days=published_within_days)`."""
    now = ensure_utc(now_utc) or datetime.now(timezone.utc)
    return now - timedelta(days=published_within_days)


def shanghai_day_utc_bounds(
    now_utc: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Return `[start_utc, end_utc)` bounds for the current Asia/Shanghai calendar day."""
    now = ensure_utc(now_utc) or datetime.now(timezone.utc)
    now_sh = now.astimezone(ASIA_SHANGHAI_TZ)
    start_sh = now_sh.replace(hour=0, minute=0, second=0, microsecond=0)
    end_sh = start_sh + timedelta(days=1)
    return start_sh.astimezone(timezone.utc), end_sh.astimezone(timezone.utc)
