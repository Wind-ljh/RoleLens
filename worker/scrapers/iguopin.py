"""Iguopin (国聘, www.iguopin.com) public job board scraper.

Polite & rate-limit-safe design:
- `robots.txt` allows crawling (`User-agent: * Disallow:`).
- Strictly serial requests with `>= 2.5s` delay between requests.
- Detects `code == 400` ("当前访问人数过多") or HTTP `429/5xx`, applies one backoff
  retry (`5.0s`), and then gracefully terminates returning any valid records already
  fetched (`status="rate_limited_partial"`), NEVER blocking other scrapers.
- Skips expired postings whose `end_time` is in the past.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from worker.scrapers.base import (
    ASIA_SHANGHAI_TZ,
    DEFAULT_SCRAPER_HEADERS,
    BaseScraper,
    RawJobPayload,
    ScrapeResult,
)

logger = logging.getLogger("jobpilot.scrapers.iguopin")

IGUOPIN_LIST_ENDPOINT = "https://gp-api.iguopin.com/api/jobs/v1/list"


def _format_iguopin_salary(item: dict[str, Any]) -> str | None:
    if item.get("is_negotiable"):
        return None
    try:
        lo = float(item.get("min_wage") or 0)
        hi = float(item.get("max_wage") or 0)
    except (TypeError, ValueError):
        return None
    if lo <= 0 and hi <= 0:
        return None
    unit = str(item.get("wage_unit_cn") or "元/月").strip()
    if lo > 0 and hi > 0:
        return f"{int(lo)}-{int(hi)}{unit}"
    return f"{int(lo or hi)}{unit}"


class IguopinScraper(BaseScraper):
    """Compliant, strictly rate-limited scraper for https://www.iguopin.com/."""

    source_platform = "iguopin"
    source_channel = "iguopin_public"
    endpoint_url = IGUOPIN_LIST_ENDPOINT
    source_timezone = ASIA_SHANGHAI_TZ

    def __init__(
        self,
        *,
        request_delay_seconds: float = 2.6,
        backoff_seconds: float = 5.0,
        page_size: int = 20,
        max_pages: int = 8,
    ) -> None:
        # Hard floor of 2.5s per user constraint
        self.request_delay_seconds = max(2.5, request_delay_seconds)
        self.backoff_seconds = max(0.0, backoff_seconds)
        self.page_size = max(5, min(20, page_size))
        self.max_pages = max(1, max_pages)

    def parse_item(
        self,
        item: dict[str, Any],
        *,
        crawled_at: datetime,
    ) -> RawJobPayload | None:
        job_id = str(item.get("job_id") or "").strip()
        title = str(item.get("job_name") or "").strip()
        company = str(item.get("company_name") or "").strip()
        if not job_id or not title or not company:
            return None

        # Skip expired postings
        end_utc = self.parse_datetime_str(str(item.get("end_time") or ""))
        if end_utc is not None and end_utc < crawled_at:
            return None

        districts = item.get("district_list") or []
        cities = [
            str(d.get("area_cn") or "").strip()
            for d in districts
            if isinstance(d, dict) and d.get("area_cn")
        ]
        city_str = " / ".join(dict.fromkeys(c for c in cities if c))[:120] or None

        rec_type_cn = str(item.get("recruitment_type_cn") or "")
        nature_cn = str(item.get("nature_cn") or "")
        if "实习" in rec_type_cn or "实习" in nature_cn:
            emp_type = "intern"
        elif "校招" in rec_type_cn or "校园" in rec_type_cn or item.get("is_graduates"):
            emp_type = "fulltime"
        else:
            emp_type = "fulltime"

        pub_utc = self.parse_datetime_str(str(item.get("start_time") or ""))
        contents = str(item.get("contents") or "").strip()
        header_lines = [f"用人单位：{company}"]
        if rec_type_cn:
            header_lines.append(f"招聘类型：{rec_type_cn}")
        if item.get("education_cn"):
            header_lines.append(f"学历要求：{item['education_cn']}")
        if item.get("experience_cn"):
            header_lines.append(f"经验要求：{item['experience_cn']}")
        if item.get("category_cn"):
            header_lines.append(f"职位类别：{item['category_cn']}")
        if item.get("end_time"):
            header_lines.append(f"截止时间：{item['end_time']}")
        raw_content = (
            "<p>" + "<br>".join(header_lines) + "</p>" + (contents or "")
        )
        detail_url = f"https://www.iguopin.com/job/detail?id={job_id}"

        return RawJobPayload(
            source_platform=self.source_platform,
            source_channel=self.source_channel,
            source_type="single_job",
            external_job_id=job_id,
            url=detail_url,
            raw_title=title,
            raw_content=raw_content,
            content_is_html=True,
            published_at=pub_utc,
            crawled_at=crawled_at,
            company_name=company,
            city=city_str,
            salary_raw=_format_iguopin_salary(item),
            degree_requirement=str(item.get("education_cn") or "").strip() or None,
            employment_type=emp_type,
            raw_payload={
                "recruitment_type_cn": rec_type_cn,
                "nature_cn": nature_cn,
                "category_cn": item.get("category_cn"),
                "is_graduates": item.get("is_graduates"),
                "end_time": item.get("end_time"),
            },
        )

    def fetch(
        self,
        *,
        limit: int = 50,
        etag: str | None = None,
        last_modified: str | None = None,
        client: httpx.Client | None = None,
        known_external_ids: set[str] | None = None,
    ) -> ScrapeResult:
        del etag, last_modified
        known = known_external_ids or set()
        own_client = client is None
        http = client or httpx.Client(
            headers=DEFAULT_SCRAPER_HEADERS, timeout=20.0, follow_redirects=True
        )

        crawled_at = datetime.now(timezone.utc)
        seen_ids: set[str] = set()
        items: list[RawJobPayload] = []
        pages_requested = 0
        raw_fetched = 0
        skipped_invalid = 0
        skipped_known = 0
        failed_count = 0
        rate_limited = False
        last_err: str | None = None

        try:
            for page_no in range(1, self.max_pages + 1):
                if len(items) >= limit:
                    break
                if page_no > 1 and self.request_delay_seconds > 0:
                    time.sleep(self.request_delay_seconds)

                payload = {"page": page_no, "page_size": self.page_size}
                body: dict[str, Any] | None = None
                for attempt in range(2):
                    try:
                        resp = http.post(self.endpoint_url, json=payload)
                        pages_requested += 1
                        if resp.status_code in (429, 502, 503, 504):
                            last_err = f"HTTP {resp.status_code}"
                            if attempt == 0:
                                time.sleep(self.backoff_seconds)
                                continue
                            rate_limited = True
                            failed_count += 1
                            break
                        if resp.status_code != 200:
                            last_err = f"HTTP {resp.status_code}"
                            failed_count += 1
                            break
                        parsed_body = resp.json()
                        code = parsed_body.get("code")
                        if code == 400 or "过多" in str(parsed_body.get("msg") or ""):
                            last_err = str(parsed_body.get("msg") or "code=400 rate limited")
                            if attempt == 0:
                                logger.info("iguopin rate limited on p%d, backing off %.1fs", page_no, self.backoff_seconds)
                                time.sleep(self.backoff_seconds)
                                continue
                            rate_limited = True
                            failed_count += 1
                            break
                        body = parsed_body
                        break
                    except Exception as exc:  # noqa: BLE001
                        last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                        failed_count += 1
                        break

                if rate_limited or body is None:
                    break

                batch = ((body.get("data") or {}).get("list")) or []
                if not batch:
                    break
                raw_fetched += len(batch)
                new_on_page = 0
                for entry in batch:
                    jid = str(entry.get("job_id") or "").strip()
                    if not jid or jid in seen_ids:
                        continue
                    seen_ids.add(jid)
                    if jid in known:
                        skipped_known += 1
                        continue
                    parsed_item = self.parse_item(entry, crawled_at=crawled_at)
                    if parsed_item is None:
                        skipped_invalid += 1
                        continue
                    items.append(parsed_item)
                    new_on_page += 1
                    if len(items) >= limit:
                        break
                if new_on_page == 0 or len(batch) < self.page_size:
                    break

            if rate_limited:
                status = "rate_limited_partial" if items else "rate_limited"
            elif items or failed_count == 0:
                status = "ok"
            else:
                status = "failed"

            return ScrapeResult(
                source_platform=self.source_platform,
                source_channel=self.source_channel,
                endpoint_url=self.endpoint_url,
                items=items,
                not_modified=False,
                last_published_at=self.max_published_at(items),
                status=status,
                pages_requested=pages_requested,
                raw_fetched=raw_fetched,
                parsed_ok=len(items),
                skipped_invalid=skipped_invalid,
                skipped_known=skipped_known,
                failed_count=failed_count,
                error_message=last_err,
            )
        finally:
            if own_client:
                http.close()
