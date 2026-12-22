"""V2EX Jobs official JSON API scraper with ETag / 304 Not Modified short-circuit.

Endpoint: `https://www.v2ex.com/api/topics/show.json?node_name=jobs`
Source timezone: UTC (Unix epoch timestamps).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from worker.scrapers.base import (
    DEFAULT_SCRAPER_HEADERS,
    BaseScraper,
    RawJobPayload,
    ScrapeResult,
)


class V2exJobsScraper(BaseScraper):
    """Compliant scraper for V2EX official jobs JSON API."""

    source_platform = "v2ex_jobs"
    source_channel = "jobs_api"
    endpoint_url = "https://www.v2ex.com/api/topics/show.json?node_name=jobs"
    source_timezone = timezone.utc

    def parse_topics(
        self,
        topics: list[dict[str, Any]],
        *,
        limit: int = 20,
        crawled_at: datetime | None = None,
    ) -> list[RawJobPayload]:
        now_utc = crawled_at or datetime.now(timezone.utc)
        if now_utc.tzinfo != timezone.utc:
            now_utc = now_utc.astimezone(timezone.utc)

        items: list[RawJobPayload] = []
        for topic in topics[:limit]:
            if not isinstance(topic, dict) or topic.get("id") is None:
                continue
            ext_id = str(topic["id"])
            url = str(topic.get("url") or f"https://www.v2ex.com/t/{ext_id}")
            created = topic.get("created")
            pub_utc = (
                datetime.fromtimestamp(float(created), tz=timezone.utc)
                if isinstance(created, (int, float))
                else None
            )
            items.append(
                RawJobPayload(
                    source_platform=self.source_platform,
                    source_channel=self.source_channel,
                    source_type="single_job",
                    external_job_id=ext_id,
                    url=url,
                    raw_title=str(topic.get("title") or ""),
                    raw_content=str(topic.get("content") or ""),
                    content_is_html=False,
                    published_at=pub_utc,
                    crawled_at=now_utc,
                    raw_payload=topic,
                )
            )
        return items

    def fetch(
        self,
        *,
        limit: int = 20,
        etag: str | None = None,
        last_modified: str | None = None,
        client: httpx.Client | None = None,
        known_external_ids: set[str] | None = None,
    ) -> ScrapeResult:
        known = known_external_ids or set()
        cond_headers: dict[str, str] = {}
        if etag:
            cond_headers["If-None-Match"] = etag
        if last_modified:
            cond_headers["If-Modified-Since"] = last_modified

        own_client = client is None
        http = client or httpx.Client(
            headers=DEFAULT_SCRAPER_HEADERS, timeout=15.0, follow_redirects=True
        )
        try:
            resp = http.get(self.endpoint_url, headers=cond_headers)
            if resp.status_code == 304:
                return ScrapeResult(
                    source_platform=self.source_platform,
                    source_channel=self.source_channel,
                    endpoint_url=self.endpoint_url,
                    items=[],
                    not_modified=True,
                    etag=resp.headers.get("etag") or etag,
                    last_modified=resp.headers.get("last-modified") or last_modified,
                    last_published_at=None,
                    status="not_modified_304",
                    pages_requested=1,
                    raw_fetched=0,
                    parsed_ok=0,
                )

            resp.raise_for_status()
            data = resp.json()
            topics = data if isinstance(data, list) else []
            parsed = self.parse_topics(topics, limit=limit)
            items = []
            skipped_known = 0
            for it in parsed:
                if it.external_job_id in known:
                    skipped_known += 1
                    continue
                items.append(it)
            return ScrapeResult(
                source_platform=self.source_platform,
                source_channel=self.source_channel,
                endpoint_url=self.endpoint_url,
                items=items,
                not_modified=False,
                etag=resp.headers.get("etag"),
                last_modified=resp.headers.get("last-modified"),
                last_published_at=self.max_published_at(items),
                status="ok",
                pages_requested=1,
                raw_fetched=len(topics),
                parsed_ok=len(items),
                skipped_known=skipped_known,
            )
        finally:
            if own_client:
                http.close()
