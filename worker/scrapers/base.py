"""Unified BaseScraper contract and UTC-normalized RawJobPayload."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Literal

import httpx

ASIA_SHANGHAI_TZ: tzinfo = timezone(timedelta(hours=8))

DEFAULT_SCRAPER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "application/json;q=0.8,*/*;q=0.7"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


@dataclass(frozen=True, slots=True)
class RawJobPayload:
    """Standardized scraper output prior to cleaning, chunking, and extraction."""

    source_platform: str
    source_channel: str
    source_type: Literal["single_job", "campus_announcement"]
    external_job_id: str
    url: str
    raw_title: str
    raw_content: str
    published_at: datetime | None
    crawled_at: datetime
    content_is_html: bool = False
    company_name: str | None = None
    city: str | None = None
    salary_raw: str | None = None
    degree_requirement: str | None = None
    employment_type: str | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.crawled_at.tzinfo != timezone.utc:
            raise ValueError("RawJobPayload.crawled_at must be UTC aware")
        if self.published_at is not None and self.published_at.tzinfo != timezone.utc:
            raise ValueError("RawJobPayload.published_at must be UTC aware")


@dataclass(frozen=True, slots=True)
class ScrapeResult:
    """Batch scrape output including incremental cache metadata and funnel stats."""

    source_platform: str
    source_channel: str
    endpoint_url: str
    items: list[RawJobPayload]
    not_modified: bool = False
    etag: str | None = None
    last_modified: str | None = None
    last_published_at: datetime | None = None
    status: str = "ok"
    pages_requested: int = 0
    raw_fetched: int = 0
    parsed_ok: int = 0
    skipped_invalid: int = 0
    skipped_known: int = 0
    failed_count: int = 0
    error_message: str | None = None


class BaseScraper(ABC):
    """Abstract base class for compliant external source scrapers."""

    source_platform: str
    source_channel: str
    endpoint_url: str
    source_timezone: tzinfo = timezone.utc

    def to_utc(self, dt: datetime | None) -> datetime | None:
        """Convert naive datetime (interpreted in `source_timezone`) or aware datetime to UTC."""
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self.source_timezone)
        return dt.astimezone(timezone.utc)

    def parse_datetime_str(
        self,
        raw: str | None,
        formats: tuple[str, ...] = (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
        ),
    ) -> datetime | None:
        if not raw:
            return None
        cleaned = raw.strip().replace("发布", "").strip()
        try:
            parsed = datetime.fromisoformat(cleaned)
            return self.to_utc(parsed)
        except ValueError:
            pass
        for fmt in formats:
            try:
                parsed = datetime.strptime(cleaned, fmt)
                return self.to_utc(parsed)
            except ValueError:
                continue
        return None

    @staticmethod
    def max_published_at(items: list[RawJobPayload]) -> datetime | None:
        return max(
            (it.published_at for it in items if it.published_at is not None),
            default=None,
        )

    @abstractmethod
    def fetch(
        self,
        *,
        limit: int = 20,
        etag: str | None = None,
        last_modified: str | None = None,
        client: httpx.Client | None = None,
    ) -> ScrapeResult:
        """Fetch raw records from the source without bypassing login or anti-bot gates."""
