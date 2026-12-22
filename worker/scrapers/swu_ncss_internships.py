"""SWU NCSS public internships JSONP API scraper.

Endpoint: `https://swu.ncss.cn/student/api/zeyuanhome/internships/`
Verified public without login (`200 OK`, JSONP `callback(...)`).
Source timezone: `Asia/Shanghai` (UTC+8) -> normalized to UTC.
"""

from __future__ import annotations

import json
import re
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

_JSONP_RE = re.compile(r"^[a-zA-Z0-9_$]+\s*\((.*)\)\s*;?\s*$", re.DOTALL)


def parse_jsonp_payload(text: str) -> dict[str, Any]:
    """Unwrap JSONP `callback({...})` or parse direct JSON object."""
    stripped = text.strip()
    m = _JSONP_RE.match(stripped)
    raw_json = m.group(1) if m else stripped
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object from NCSS internships API")
    return data


def _format_ncss_salary(low: Any, high: Any) -> str:
    try:
        lo = float(low or 0)
        hi = float(high or 0)
        if lo <= 0 and hi <= 0:
            return "面议"
        lo_str = f"{lo:g}"
        hi_str = f"{hi:g}"
        return f"{lo_str}K-{hi_str}K"
    except (TypeError, ValueError):
        return "面议"


class SwuNcssInternshipsScraper(BaseScraper):
    """Compliant scraper for SWU NCSS public internships JSONP endpoint."""

    source_platform = "swu_ncss"
    source_channel = "internships"
    endpoint_url = "https://swu.ncss.cn/student/api/zeyuanhome/internships/"
    source_timezone = ASIA_SHANGHAI_TZ

    def parse_response_text(
        self,
        response_text: str,
        *,
        limit: int = 20,
        crawled_at: datetime | None = None,
    ) -> list[RawJobPayload]:
        payload = parse_jsonp_payload(response_text)
        if not payload.get("flag"):
            return []

        raw_list = ((payload.get("data") or {}).get("list")) or []
        now_utc = crawled_at or datetime.now(timezone.utc)
        if now_utc.tzinfo != timezone.utc:
            now_utc = now_utc.astimezone(timezone.utc)

        items: list[RawJobPayload] = []
        for entry in raw_list[:limit]:
            if not isinstance(entry, dict):
                continue
            job_id = str(entry.get("jobId") or "").strip()
            job_name = str(entry.get("jobName") or "").strip()
            if not job_id or not job_name:
                continue

            corp_name = str(entry.get("corpName") or "").strip() or None
            area_name = str(entry.get("areaName") or "").strip() or None
            degree_name = str(entry.get("degreeName") or "").strip() or None
            salary_raw = _format_ncss_salary(
                entry.get("lowMonthPay"), entry.get("highMonthPay")
            )
            prop = str(entry.get("property") or "").strip()
            industry = str(entry.get("primaryIndustryName") or "").strip()

            # Parse optional publish/update timestamp (ms epoch or datetime string in Asia/Shanghai)
            pub_utc: datetime | None = None
            raw_time = (
                entry.get("publishDate")
                or entry.get("updateTime")
                or entry.get("createTime")
            )
            if isinstance(raw_time, (int, float)) and raw_time > 0:
                sec = raw_time / 1000.0 if raw_time > 1e12 else float(raw_time)
                pub_utc = datetime.fromtimestamp(sec, tz=timezone.utc)
            elif isinstance(raw_time, str):
                pub_utc = self.parse_datetime_str(raw_time)

            summary_lines = [
                f"实习岗位：{job_name}",
                f"招聘单位：{corp_name or '未披露'}",
                f"工作地点：{area_name or '未披露'}",
                f"学历要求：{degree_name or '不限'}",
                f"薪资范围：{salary_raw}",
            ]
            if prop or industry:
                summary_lines.append(
                    f"单位性质与行业：{' | '.join(x for x in (prop, industry) if x)}"
                )
            if entry.get("jobDesc"):
                summary_lines.append(str(entry["jobDesc"]).strip())

            detail_url = f"https://swu.ncss.cn/student/jobs/{job_id}/detail.html"
            items.append(
                RawJobPayload(
                    source_platform=self.source_platform,
                    source_channel=self.source_channel,
                    source_type="single_job",
                    external_job_id=job_id,
                    url=detail_url,
                    raw_title=job_name,
                    raw_content="\n".join(summary_lines),
                    content_is_html=False,
                    published_at=pub_utc,
                    crawled_at=now_utc,
                    company_name=corp_name,
                    city=area_name,
                    salary_raw=salary_raw,
                    degree_requirement=degree_name,
                    employment_type="intern",
                    raw_payload=entry,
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
    ) -> ScrapeResult:
        del etag, last_modified
        headers = {**DEFAULT_SCRAPER_HEADERS, "Referer": "https://swu.ncss.cn/"}
        own_client = client is None
        http = client or httpx.Client(headers=headers, timeout=15.0, follow_redirects=True)
        try:
            resp = http.get(
                self.endpoint_url,
                params={"callback": "jQueryJobPilot"},
                headers={"Referer": "https://swu.ncss.cn/"},
            )
            resp.raise_for_status()
            items = self.parse_response_text(resp.text, limit=limit)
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
            )
        finally:
            if own_client:
                http.close()
