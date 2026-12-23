"""National College Student Employment Service Platform (ncss.cn) public scraper.

Uses ONLY the public, unauthenticated JSON search endpoint:
  `GET https://www.ncss.cn/student/jobs/jobslist/ajax/`

Because anonymous `detail.html` omits full prose descriptions, this scraper builds
clean, truthful structured summary text STRICTLY from fields returned by the list
API (zero fabrication of missing fields), preserves the original official URL, and
marks `raw_payload["structured_list_record"] = True` for `quality.py`.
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

logger = logging.getLogger("jobpilot.scrapers.ncss_national")

NCSS_LIST_ENDPOINT = "https://www.ncss.cn/student/jobs/jobslist/ajax/"

# Diverse query slices to respect anonymous 50-record window while covering all majors & regions.
DEFAULT_QUERY_SLICES: tuple[dict[str, str], ...] = (
    # Campus full-time across major provinces
    {"jobType": "01", "areaCode": ""},
    {"jobType": "01", "areaCode": "500000"},  # 重庆
    {"jobType": "01", "areaCode": "510000"},  # 四川
    {"jobType": "01", "areaCode": "110000"},  # 北京
    {"jobType": "01", "areaCode": "310000"},  # 上海
    {"jobType": "01", "areaCode": "440000"},  # 广东
    {"jobType": "01", "areaCode": "330000"},  # 浙江
    {"jobType": "01", "areaCode": "320000"},  # 江苏
    {"jobType": "01", "areaCode": "420000"},  # 湖北
    {"jobType": "01", "areaCode": "610000"},  # 陕西
    # Campus full-time targeted by all 10 disciplines (extra depth on weak domains)
    {"jobType": "01", "jobName": "医药"},
    {"jobType": "01", "jobName": "药学"},
    {"jobType": "01", "jobName": "临床"},
    {"jobType": "01", "jobName": "护理"},
    {"jobType": "01", "jobName": "生物"},
    {"jobType": "01", "jobName": "传媒"},
    {"jobType": "01", "jobName": "编辑"},
    {"jobType": "01", "jobName": "记者"},
    {"jobType": "01", "jobName": "新媒体"},
    {"jobType": "01", "jobName": "公关"},
    {"jobType": "01", "jobName": "设计"},
    {"jobType": "01", "jobName": "UI"},
    {"jobType": "01", "jobName": "产品"},
    {"jobType": "01", "jobName": "算法"},
    {"jobType": "01", "jobName": "前端"},
    {"jobType": "01", "jobName": "后端"},
    {"jobType": "01", "jobName": "Java"},
    {"jobType": "01", "jobName": "Python"},
    {"jobType": "01", "jobName": "测试"},
    {"jobType": "01", "jobName": "嵌入式"},
    {"jobType": "01", "jobName": "开发"},
    {"jobType": "01", "jobName": "数据"},
    {"jobType": "01", "jobName": "财务"},
    {"jobType": "01", "jobName": "会计"},
    {"jobType": "01", "jobName": "金融"},
    {"jobType": "01", "jobName": "审计"},
    {"jobType": "01", "jobName": "运营"},
    {"jobType": "01", "jobName": "市场"},
    {"jobType": "01", "jobName": "法务"},
    {"jobType": "01", "jobName": "人力"},
    {"jobType": "01", "jobName": "机械"},
    {"jobType": "01", "jobName": "电气"},
    {"jobType": "01", "jobName": "化工"},
    {"jobType": "01", "jobName": "教师"},
    {"jobType": "01", "jobName": "科研"},
    # Internships across disciplines
    {"jobType": "02", "jobName": "实习"},
    {"jobType": "02", "jobName": "医药"},
    {"jobType": "02", "jobName": "传媒"},
    {"jobType": "02", "jobName": "新媒体"},
    {"jobType": "02", "jobName": "策划"},
    {"jobType": "02", "jobName": "设计"},
    {"jobType": "02", "jobName": "产品"},
    {"jobType": "02", "jobName": "算法"},
    {"jobType": "02", "jobName": "前端"},
    {"jobType": "02", "jobName": "研发"},
    {"jobType": "02", "jobName": "财务"},
    {"jobType": "02", "jobName": "运营"},
    {"jobType": "02", "jobName": "法务"},
    {"jobType": "02", "jobName": "教育"},
)


def _format_ncss_salary(low: Any, high: Any) -> str | None:
    try:
        lo = float(low) if low is not None and str(low).strip() != "" else None
        hi = float(high) if high is not None and str(high).strip() != "" else None
    except (TypeError, ValueError):
        return None
    if lo is None and hi is None:
        return None
    if (lo or 0.0) <= 0.0 and (hi or 0.0) <= 0.0:
        return None

    def _fmt(v: float) -> str:
        return str(int(v)) if v.is_integer() else f"{v:.1f}"

    if lo is not None and hi is not None and hi > 0:
        return f"{_fmt(lo)}K-{_fmt(hi)}K"
    if lo is not None and lo > 0:
        return f"{_fmt(lo)}K+"
    if hi is not None and hi > 0:
        return f"最高{_fmt(hi)}K"
    return None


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


def _build_structured_description(
    item: dict[str, Any],
    *,
    salary_raw: str | None,
    employment_label: str,
    published_utc: datetime | None,
) -> str:
    """Assemble clean factual text strictly from returned list API fields."""
    lines: list[str] = []
    title = str(item.get("jobName") or "").strip()
    company = str(item.get("recName") or "").strip()
    if title:
        lines.append(f"岗位名称：{title}")
    if company:
        lines.append(f"用人单位：{company}")
    lines.append(f"招聘类型：{employment_label}")

    city = str(item.get("areaCodeName") or "").strip()
    if city:
        lines.append(f"工作地点：{city}")

    if salary_raw:
        lines.append(f"参考薪资：{salary_raw}/月")

    degree = str(item.get("degreeName") or "").strip()
    if degree:
        lines.append(f"学历要求：{degree}")

    major = str(item.get("major") or "").strip()
    if major:
        lines.append(f"专业要求：{major}")

    head_count = item.get("headCount")
    if head_count not in (None, "", 0, "0"):
        lines.append(f"招聘人数：{head_count}人")

    prop = str(item.get("property") or "").strip()
    scale = str(item.get("recScale") or "").strip()
    unit_meta = " · ".join(p for p in (prop, scale) if p)
    if unit_meta:
        lines.append(f"单位信息：{unit_meta}")

    if published_utc is not None:
        pub_local = published_utc.astimezone(ASIA_SHANGHAI_TZ).strftime("%Y-%m-%d")
        lines.append(f"发布日期：{pub_local}")

    lines.append(
        "说明：本岗位来自国家大学生就业服务平台公开检索接口，完整岗位职责与报名要求请点击原始投递链接查看。"
    )
    return "\n".join(lines)


class NcssNationalScraper(BaseScraper):
    """Compliant paginated scraper for https://www.ncss.cn/."""

    source_platform = "ncss_national"
    source_channel = "national_jobs"
    endpoint_url = NCSS_LIST_ENDPOINT
    source_timezone = ASIA_SHANGHAI_TZ

    def __init__(
        self,
        *,
        request_delay_seconds: float = 0.2,
        page_size: int = 10,
        max_pages_per_slice: int = 4,
        query_slices: tuple[dict[str, str], ...] = DEFAULT_QUERY_SLICES,
    ) -> None:
        self.request_delay_seconds = request_delay_seconds
        self.page_size = max(1, min(10, page_size))
        self.max_pages_per_slice = max(1, max_pages_per_slice)
        self.query_slices = query_slices

    def parse_item(
        self,
        item: dict[str, Any],
        *,
        job_type_code: str,
        crawled_at: datetime,
    ) -> RawJobPayload | None:
        job_id = str(item.get("jobId") or "").strip()
        title = str(item.get("jobName") or "").strip()
        company = str(item.get("recName") or "").strip()
        if not job_id or not title or not company:
            return None

        # Filter obvious low-signal casual labor titles from internship slice
        if job_type_code == "02" and title in ("寒假工", "暑假工", "临时工"):
            return None

        salary_raw = _format_ncss_salary(item.get("lowMonthPay"), item.get("highMonthPay"))
        city = str(item.get("areaCodeName") or "").strip() or None
        degree = str(item.get("degreeName") or "").strip() or None
        published_utc = _ms_to_utc(item.get("publishDate")) or _ms_to_utc(
            item.get("updateDate")
        )
        employment_type = "intern" if job_type_code == "02" else "fulltime"
        employment_label = "实习" if job_type_code == "02" else "校招全职"
        detail_url = f"https://www.ncss.cn/student/jobs/{job_id}/detail.html"

        desc = _build_structured_description(
            item,
            salary_raw=salary_raw,
            employment_label=employment_label,
            published_utc=published_utc,
        )

        payload_meta: dict[str, Any] = {
            "structured_list_record": True,
            "jobType": job_type_code,
            "major": item.get("major"),
            "property": item.get("property"),
            "recScale": item.get("recScale"),
            "headCount": item.get("headCount"),
            "recruitType": item.get("recruitType"),
        }

        return RawJobPayload(
            source_platform=self.source_platform,
            source_channel=f"national_{employment_type}",
            source_type="single_job",
            external_job_id=job_id,
            url=detail_url,
            raw_title=title,
            raw_content=desc,
            content_is_html=False,
            published_at=published_utc,
            crawled_at=crawled_at,
            company_name=company,
            city=city,
            salary_raw=salary_raw,
            degree_requirement=degree,
            employment_type=employment_type,
            raw_payload=payload_meta,
        )

    def fetch(
        self,
        *,
        limit: int = 120,
        etag: str | None = None,
        last_modified: str | None = None,
        client: httpx.Client | None = None,
        known_external_ids: set[str] | None = None,
    ) -> ScrapeResult:
        del etag, last_modified
        known = known_external_ids or set()
        own_client = client is None
        http = client or httpx.Client(
            headers=DEFAULT_SCRAPER_HEADERS, timeout=18.0, follow_redirects=True
        )

        crawled_at = datetime.now(timezone.utc)
        seen_ids: set[str] = set()
        items: list[RawJobPayload] = []
        pages_requested = 0
        raw_fetched = 0
        skipped_invalid = 0
        skipped_known = 0
        failed_count = 0
        last_err: str | None = None

        # Balance campus fulltime (01) and intern (02), then allow spillover up to limit
        fulltime_cap = max(1, int(limit * 0.65))
        intern_cap = max(1, limit - fulltime_cap)
        counts_by_type = {"01": 0, "02": 0}

        try:
            for pass_no in range(2):
                if len(items) >= limit:
                    break
                for sl in self.query_slices:
                    if len(items) >= limit:
                        break
                    jt = sl.get("jobType", "01")
                    if pass_no == 0:
                        if jt == "01" and counts_by_type["01"] >= fulltime_cap:
                            continue
                        if jt == "02" and counts_by_type["02"] >= intern_cap:
                            continue
                    else:
                        if jt == "01" and counts_by_type["01"] < fulltime_cap:
                            continue
                        if jt == "02" and counts_by_type["02"] < intern_cap:
                            continue

                    for page_no in range(1, self.max_pages_per_slice + 1):
                        if len(items) >= limit:
                            break
                        params = {
                            "jobType": jt,
                            "areaCode": sl.get("areaCode", ""),
                            "jobName": sl.get("jobName", ""),
                            "monthPay": "",
                            "industrySectors": "",
                            "property": "",
                            "categoryCode": "",
                            "memberLevel": "",
                            "recruitType": "",
                            "offset": str(page_no),
                            "limit": str(self.page_size),
                        }
                        try:
                            resp = http.get(self.endpoint_url, params=params)
                            pages_requested += 1
                            if resp.status_code != 200:
                                failed_count += 1
                                last_err = f"HTTP {resp.status_code}"
                                break
                            data = resp.json()
                        except Exception as exc:  # noqa: BLE001
                            failed_count += 1
                            last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                            logger.warning("ncss_national slice %s p%d failed: %s", sl, page_no, last_err)
                            break

                        if not data.get("flag"):
                            break
                        batch_list = ((data.get("data") or {}).get("list")) or []
                        if not batch_list:
                            break

                        raw_fetched += len(batch_list)
                        new_on_page = 0
                        for entry in batch_list:
                            jid = str(entry.get("jobId") or "").strip()
                            if not jid or jid in seen_ids:
                                continue
                            seen_ids.add(jid)
                            if jid in known:
                                skipped_known += 1
                                continue
                            parsed = self.parse_item(
                                entry, job_type_code=jt, crawled_at=crawled_at
                            )
                            if parsed is None:
                                skipped_invalid += 1
                                continue
                            items.append(parsed)
                            counts_by_type[jt] = counts_by_type.get(jt, 0) + 1
                            new_on_page += 1
                            if len(items) >= limit:
                                break
                            if pass_no == 0 and jt == "01" and counts_by_type["01"] >= fulltime_cap:
                                break
                            if pass_no == 0 and jt == "02" and counts_by_type["02"] >= intern_cap:
                                break

                        if new_on_page == 0:
                            break
                        if self.request_delay_seconds > 0:
                            time.sleep(self.request_delay_seconds)

            status = "ok" if items or failed_count == 0 else "failed"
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
