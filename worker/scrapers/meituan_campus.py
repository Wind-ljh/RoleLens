"""Meituan official campus & internship scraper (`zhaopin.meituan.com`).

Uses the public, unauthenticated JSON search API:
  `POST https://zhaopin.meituan.com/api/official/job/getJobList`
  - `jobType`: code `"1"` = 校招全职, code `"2"` = 实习

Full `jobDuty`, `jobRequirement`, `precedence`, `cityList`, `jobFamily`, and
`jobFamilyGroup` are returned directly in the list response, covering all job
families (职能/运营/产品/市场营销/设计/商业分析/技术).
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

logger = logging.getLogger("jobpilot.scrapers.meituan_campus")

MEITUAN_LIST_ENDPOINT = "https://zhaopin.meituan.com/api/official/job/getJobList"


def _ms_to_utc(raw: Any) -> datetime | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = float(raw)
        if val > 1e11:
            return datetime.fromtimestamp(val / 1000.0, tz=timezone.utc)
        if val > 1e8:
            return datetime.fromtimestamp(val, tz=timezone.utc)
    except (TypeError, ValueError):
        return None
    return None


def _compose_meituan_text(item: dict[str, Any], *, emp_label: str) -> str:
    sections: list[str] = []
    family = str(item.get("jobFamily") or "").strip()
    family_group = str(item.get("jobFamilyGroup") or "").strip()
    dept = str(item.get("department") or "").strip()
    meta_parts = [emp_label]
    if family:
        meta_parts.append(family)
    if family_group and family_group != family:
        meta_parts.append(family_group)
    if dept:
        meta_parts.append(dept)
    sections.append("岗位类别：" + " / ".join(meta_parts))

    for header, key in (
        ("岗位职责", "jobDuty"),
        ("岗位要求", "jobRequirement"),
        ("加分项", "precedence"),
        ("岗位亮点", "highLight"),
        ("部门简介", "departmentIntro"),
        ("补充说明", "otherInfo"),
    ):
        val = str(item.get(key) or "").strip()
        if val:
            sections.append(f"{header}：\n{val}")

    if len(sections) == 1:
        desc = str(item.get("desc") or "").strip()
        if desc:
            sections.append(f"岗位描述：\n{desc}")
    return "\n\n".join(sections)


class MeituanCampusScraper(BaseScraper):
    """Compliant scraper for Meituan official campus full-time & internship postings."""

    source_platform = "meituan_campus"
    source_channel = "meituan_official"
    endpoint_url = MEITUAN_LIST_ENDPOINT
    source_timezone = ASIA_SHANGHAI_TZ

    def __init__(
        self,
        *,
        request_delay_seconds: float = 0.25,
        page_size: int = 30,
        max_pages_per_type: int = 15,
    ) -> None:
        self.request_delay_seconds = request_delay_seconds
        self.page_size = max(10, min(50, page_size))
        self.max_pages_per_type = max(1, max_pages_per_type)

    def parse_item(
        self,
        item: dict[str, Any],
        *,
        job_type_code: str,
        crawled_at: datetime,
    ) -> RawJobPayload | None:
        job_union_id = str(item.get("jobUnionId") or "").strip()
        title = str(item.get("name") or "").strip()
        if not job_union_id or not title:
            return None

        cities = [
            str(c.get("name") or "").strip().rstrip("市")
            for c in (item.get("cityList") or [])
            if isinstance(c, dict) and c.get("name")
        ]
        city_str = " / ".join(dict.fromkeys(c for c in cities if c))[:120] or None

        employment_type = "intern" if job_type_code == "2" else "fulltime"
        emp_label = "实习" if job_type_code == "2" else "校招全职"
        published_utc = _ms_to_utc(item.get("refreshTime")) or _ms_to_utc(
            item.get("firstPostTime")
        )
        detail_url = (
            f"https://zhaopin.meituan.com/web/position/detail"
            f"?jobUnionId={job_union_id}&highlightType=campus"
        )
        content = _compose_meituan_text(item, emp_label=emp_label)

        return RawJobPayload(
            source_platform=self.source_platform,
            source_channel=f"meituan_{employment_type}",
            source_type="single_job",
            external_job_id=job_union_id,
            url=detail_url,
            raw_title=title,
            raw_content=content,
            content_is_html=False,
            published_at=published_utc,
            crawled_at=crawled_at,
            company_name="美团",
            city=city_str,
            employment_type=employment_type,
            raw_payload={
                "jobFamily": item.get("jobFamily"),
                "jobFamilyGroup": item.get("jobFamilyGroup"),
                "department": item.get("department"),
                "projectName": item.get("projectName"),
                "jobType": job_type_code,
            },
        )

    def fetch(
        self,
        *,
        limit: int = 100,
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
        candidates_by_type: dict[str, list[RawJobPayload]] = {"1": [], "2": []}
        pages_requested = 0
        raw_fetched = 0
        skipped_invalid = 0
        skipped_known = 0
        failed_count = 0
        last_err: str | None = None

        try:
            # Fetch both campus fulltime (1) and internship (2) pools, then balance by jobFamily
            for code in ("2", "1"):
                for page_no in range(1, self.max_pages_per_type + 1):
                    body = {
                        "page": {"pageNo": page_no, "pageSize": self.page_size},
                        "jobType": [{"code": code, "subCode": []}],
                    }
                    try:
                        resp = http.post(self.endpoint_url, json=body)
                        pages_requested += 1
                        if resp.status_code != 200:
                            failed_count += 1
                            last_err = f"HTTP {resp.status_code}"
                            break
                        data = (resp.json().get("data")) or {}
                    except Exception as exc:  # noqa: BLE001
                        failed_count += 1
                        last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                        logger.warning("meituan_campus type=%s p%d failed: %s", code, page_no, last_err)
                        break

                    batch = data.get("list") or []
                    if not batch:
                        break
                    raw_fetched += len(batch)
                    new_on_page = 0
                    for entry in batch:
                        uid = str(entry.get("jobUnionId") or "").strip()
                        if not uid or uid in seen_ids:
                            continue
                        seen_ids.add(uid)
                        if uid in known:
                            skipped_known += 1
                            continue
                        parsed = self.parse_item(
                            entry, job_type_code=code, crawled_at=crawled_at
                        )
                        if parsed is None:
                            skipped_invalid += 1
                            continue
                        candidates_by_type[code].append(parsed)
                        new_on_page += 1
                    if new_on_page == 0 or len(batch) < self.page_size:
                        break
                    if self.request_delay_seconds > 0:
                        time.sleep(self.request_delay_seconds)

            # Balanced selection across job families and between intern/fulltime
            selected = self._select_balanced(candidates_by_type, limit=limit)
            status = "ok" if selected or failed_count == 0 else "failed"
            return ScrapeResult(
                source_platform=self.source_platform,
                source_channel=self.source_channel,
                endpoint_url=self.endpoint_url,
                items=selected,
                not_modified=False,
                last_published_at=self.max_published_at(selected),
                status=status,
                pages_requested=pages_requested,
                raw_fetched=raw_fetched,
                parsed_ok=len(selected),
                skipped_invalid=skipped_invalid,
                skipped_known=skipped_known,
                failed_count=failed_count,
                error_message=last_err,
            )
        finally:
            if own_client:
                http.close()

    @staticmethod
    def _select_balanced(
        pools: dict[str, list[RawJobPayload]],
        *,
        limit: int,
    ) -> list[RawJobPayload]:
        """Round-robin across jobFamily buckets within campus & intern pools."""
        by_family: dict[str, list[RawJobPayload]] = {}
        for code in ("2", "1"):
            for item in pools.get(code) or []:
                fam = str(item.raw_payload.get("jobFamily") or "其他")
                key = f"{code}:{fam}"
                by_family.setdefault(key, []).append(item)

        selected: list[RawJobPayload] = []
        keys = sorted(by_family.keys())
        while keys and len(selected) < limit:
            next_keys: list[str] = []
            for k in keys:
                bucket = by_family[k]
                if bucket:
                    selected.append(bucket.pop(0))
                    if len(selected) >= limit:
                        break
                if bucket:
                    next_keys.append(k)
            keys = next_keys
        return selected
