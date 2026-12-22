"""Config-driven multi-university campus recruitment scraper.

Supports two verified public Chinese university career SaaS templates:
1. `cqbys` (云就业 SSR, e.g. SWU, CQU, SWUPL, CQNU, CQUPT):
   - Real pagination verified at `/campus/index/page/{page_no}`
   - Stops paging immediately if a page yields 0 new `external_job_id`s
   - Decodes public inline `zlib + Base64` SSR payload without login or font bypass
2. `frontpage_json` (e.g. WHU `xsjy.whu.edu.cn/f/recruitmentinfo/ajax_frontRecruitinfo`):
   - Public paginated POST JSON returning title, company, education, major, and detail URL
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from worker.scrapers.base import (
    ASIA_SHANGHAI_TZ,
    DEFAULT_SCRAPER_HEADERS,
    BaseScraper,
    RawJobPayload,
    ScrapeResult,
)

logger = logging.getLogger("jobpilot.scrapers.yunjiuye_campus")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCHOOLS_CONFIG_PATH = REPO_ROOT / "config" / "yunjiuye_schools.json"

GENERIC_UNZIP_RE = re.compile(
    r'(?:\$\(["\'](?P<selector>[^"\']+)["\']\)[^{]*\{[^{}]*?)?'
    r'Base64\.decode\(\s*unzip\(\s*["\'](?P<b64>[^"\']+)["\']\s*\)'
    r"\.substr\(\s*(?P<s1>\d+)\s*\)\s*\)\.substr\(\s*(?P<s2>\d+)\s*\)",
    re.DOTALL,
)
DETAIL_HREF_RE = re.compile(r"/campus/view/id/(\d+)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class UniversitySchoolConfig:
    source_platform: str
    school_name: str
    channel: str
    endpoint_url: str
    template: Literal["cqbys", "frontpage_json"] = "cqbys"
    base_url: str | None = None
    default_limit: int = 20
    enabled: bool = True


def load_university_configs(
    path: Path = DEFAULT_SCHOOLS_CONFIG_PATH,
) -> list[UniversitySchoolConfig]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[UniversitySchoolConfig] = []
    for raw in data.get("schools") or []:
        if not raw.get("enabled", True):
            continue
        tpl = str(raw.get("template") or "cqbys")
        if tpl not in ("cqbys", "frontpage_json"):
            tpl = "cqbys"
        out.append(
            UniversitySchoolConfig(
                source_platform=str(raw["source_platform"]),
                school_name=str(raw.get("school_name") or raw["source_platform"]),
                channel=str(raw.get("channel") or f"{raw['source_platform']}_campus"),
                endpoint_url=str(raw["endpoint_url"]),
                template=tpl,  # type: ignore[arg-type]
                base_url=raw.get("base_url"),
                default_limit=int(raw.get("default_limit") or 20),
                enabled=bool(raw.get("enabled", True)),
            )
        )
    return out


def decode_cqbys_inline_fragments(html: str) -> tuple[str, list[str]]:
    """Decode public inline `zlib + Base64` SSR fragments embedded by cqbys."""
    fragments: list[str] = []
    expanded = html
    for match in GENERIC_UNZIP_RE.finditer(html):
        try:
            selector = match.group("selector") or ""
            b64_payload = match.group("b64")
            s1 = int(match.group("s1"))
            s2 = int(match.group("s2"))
            unzipped = zlib.decompress(base64.b64decode(b64_payload)).decode(
                "utf-8", "replace"
            )
            inner_html = base64.b64decode(unzipped[s1:]).decode("utf-8", "replace")[s2:]
            fragments.append(inner_html)
            if selector.startswith("#"):
                tid = selector[1:]
                sec_re = re.compile(
                    rf'<(?:section|div)[^>]*id=["\']{re.escape(tid)}["\'][^>]*>.*?</(?:section|div)>',
                    re.DOTALL | re.IGNORECASE,
                )
                expanded = sec_re.sub(
                    lambda _, h=inner_html, i=tid: f'<div id="{i}" data-hydrated="true">{h}</div>',
                    expanded,
                    count=1,
                )
        except Exception:  # noqa: BLE001
            continue
    return expanded, fragments


class YunjiuyeCampusScraper(BaseScraper):
    """Generic compliant campus announcement scraper driven by `yunjiuye_schools.json`."""

    source_timezone = ASIA_SHANGHAI_TZ

    def __init__(
        self,
        school: UniversitySchoolConfig,
        *,
        detail_delay_seconds: float = 0.15,
        max_pages: int = 3,
    ) -> None:
        self.school = school
        self.source_platform = school.source_platform
        self.source_channel = school.channel
        self.endpoint_url = school.endpoint_url
        self.detail_delay_seconds = detail_delay_seconds
        self.max_pages = max(1, max_pages)

    def _page_url(self, page_no: int) -> str:
        base = self.endpoint_url.rstrip("/")
        if page_no <= 1:
            return base
        return f"{base}/index/page/{page_no}"

    def parse_list_html(
        self, html: str, base_url: str, limit: int = 20
    ) -> list[dict[str, str | None]]:
        expanded, _ = decode_cqbys_inline_fragments(html)
        soup = BeautifulSoup(expanded, "lxml")
        entries: list[dict[str, str | None]] = []
        seen: set[str] = set()
        for ul in soup.select("ul.infoList"):
            anchor = ul.find("a", href=DETAIL_HREF_RE)
            if not anchor:
                continue
            href = str(anchor.get("href") or "").strip()
            abs_url = urljoin(base_url, href)
            if abs_url in seen:
                continue
            m = DETAIL_HREF_RE.search(href)
            lis = [li.get_text(" ", strip=True) for li in ul.find_all("li")]
            seen.add(abs_url)
            entries.append(
                {
                    "external_job_id": m.group(1) if m else None,
                    "title": anchor.get_text(" ", strip=True),
                    "url": abs_url,
                    "published_at_raw": lis[-1] if len(lis) >= 2 else None,
                }
            )
            if len(entries) >= limit:
                break
        return entries

    @staticmethod
    def extract_detail_html(html: str) -> str:
        expanded, fragments = decode_cqbys_inline_fragments(html)
        if fragments:
            return "\n".join(fragments)
        soup = BeautifulSoup(expanded, "lxml")
        node = (
            soup.select_one(".v_news_content, .dm-cont, .detail-content, .infoBox, #mn")
            or soup.body
        )
        return str(node) if node is not None else ""

    def _fetch_cqbys(
        self,
        http: httpx.Client,
        *,
        limit: int,
        known_external_ids: set[str],
    ) -> ScrapeResult:
        crawled_at = datetime.now(timezone.utc)
        seen_ids: set[str] = set()
        pending_entries: list[dict[str, str | None]] = []
        pages_requested = 0
        raw_fetched = 0
        skipped_known = 0
        failed_count = 0
        last_err: str | None = None

        for page_no in range(1, self.max_pages + 1):
            if len(pending_entries) >= limit:
                break
            url = self._page_url(page_no)
            try:
                list_resp = http.get(url)
                pages_requested += 1
                list_resp.raise_for_status()
            except Exception as exc:  # noqa: BLE001
                failed_count += 1
                last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                logger.warning("%s list page %d failed: %s", self.source_platform, page_no, last_err)
                break

            entries = self.parse_list_html(list_resp.text, str(list_resp.url), limit=50)
            if not entries:
                break
            raw_fetched += len(entries)
            new_on_page = 0
            for entry in entries:
                ext_id = str(entry.get("external_job_id") or "").strip()
                if not ext_id:
                    ext_id = str(entry.get("url") or "").rsplit("/", 1)[-1]
                if not ext_id or ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)
                new_on_page += 1
                if ext_id in known_external_ids:
                    skipped_known += 1
                    continue
                pending_entries.append({**entry, "external_job_id": ext_id})
                if len(pending_entries) >= limit:
                    break
            # Guard against sites ignoring page numbers and repeating page 1
            if new_on_page == 0:
                break

        items: list[RawJobPayload] = []
        skipped_invalid = 0
        for idx, entry in enumerate(pending_entries):
            detail_url = str(entry["url"])
            ext_id = str(entry["external_job_id"])
            try:
                detail_resp = http.get(detail_url)
                if detail_resp.status_code != 200:
                    failed_count += 1
                    continue
                if any(kw in str(detail_resp.url).lower() for kw in ("/login", "/user/student")):
                    skipped_invalid += 1
                    continue
                raw_html_body = self.extract_detail_html(detail_resp.text)
                published_utc = self.parse_datetime_str(entry.get("published_at_raw"))
                items.append(
                    RawJobPayload(
                        source_platform=self.source_platform,
                        source_channel=self.source_channel,
                        source_type="campus_announcement",
                        external_job_id=ext_id,
                        url=detail_url,
                        raw_title=str(entry.get("title") or "").strip(),
                        raw_content=raw_html_body,
                        content_is_html=True,
                        published_at=published_utc,
                        crawled_at=crawled_at,
                        raw_payload={
                            "school_name": self.school.school_name,
                            "channel": self.source_channel,
                            "published_at_raw": entry.get("published_at_raw"),
                        },
                    )
                )
            except Exception as exc:  # noqa: BLE001
                failed_count += 1
                last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
            if self.detail_delay_seconds > 0 and idx < len(pending_entries) - 1:
                time.sleep(self.detail_delay_seconds)

        status = "ok" if items or (failed_count == 0) else "failed"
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

    def _fetch_frontpage_json(
        self,
        http: httpx.Client,
        *,
        limit: int,
        known_external_ids: set[str],
    ) -> ScrapeResult:
        crawled_at = datetime.now(timezone.utc)
        base_url = self.school.base_url or "https://xsjy.whu.edu.cn"
        seen_ids: set[str] = set()
        items: list[RawJobPayload] = []
        pages_requested = 0
        raw_fetched = 0
        skipped_invalid = 0
        skipped_known = 0
        failed_count = 0
        last_err: str | None = None
        page_size = min(20, max(5, limit))

        for page_no in range(1, self.max_pages + 1):
            if len(items) >= limit:
                break
            try:
                resp = http.post(
                    self.endpoint_url,
                    data={"pageNo": str(page_no), "pageSize": str(page_size)},
                )
                pages_requested += 1
                resp.raise_for_status()
                body = resp.json()
            except Exception as exc:  # noqa: BLE001
                failed_count += 1
                last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                logger.warning("%s json page %d failed: %s", self.source_platform, page_no, last_err)
                break

            entries = ((body.get("object") or {}).get("list")) or []
            if not entries:
                break
            raw_fetched += len(entries)
            new_on_page = 0
            for entry in entries:
                ext_id = str(entry.get("id") or "").strip()
                title = str(entry.get("title") or "").strip()
                if not ext_id or not title:
                    skipped_invalid += 1
                    continue
                if ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)
                new_on_page += 1
                if ext_id in known_external_ids:
                    skipped_known += 1
                    continue

                rel_url = str(entry.get("url") or f"/f/recruitmentinfo/show?recruitmentId={ext_id}")
                detail_url = urljoin(base_url, rel_url)
                corp = str(entry.get("corporationName") or "").strip() or None
                edu = str(entry.get("education") or "").strip() or None
                major = str(entry.get("majorName") or "").strip() or None
                pos_num = entry.get("positionNum")
                start_raw = str(entry.get("startTime") or "").strip() or None
                end_raw = str(entry.get("endTime") or "").strip() or None
                pub_utc = self.parse_datetime_str(start_raw)
                corp_info = entry.get("corporationinfo") or {}
                nature = str(corp_info.get("corporationNatureValue") or "").strip()
                scale = str(corp_info.get("corporationScaleValue") or "").strip()

                lines = [f"招聘标题：{title}"]
                if corp:
                    lines.append(f"用人单位：{corp}")
                if edu:
                    lines.append(f"学历要求：{edu}")
                if major:
                    lines.append(f"面向专业：{major}")
                if pos_num not in (None, "", 0, "0"):
                    lines.append(f"需求人数：{pos_num}人")
                unit_meta = " · ".join(p for p in (nature, scale) if p)
                if unit_meta:
                    lines.append(f"单位性质：{unit_meta}")
                if start_raw:
                    lines.append(f"发布时间：{start_raw}")
                if end_raw:
                    lines.append(f"截止时间：{end_raw}")
                lines.append(
                    f"来源说明：本公告来自{self.school.school_name}就业信息网公开列表，完整岗位简章与报名方式请查看原始链接。"
                )

                items.append(
                    RawJobPayload(
                        source_platform=self.source_platform,
                        source_channel=self.source_channel,
                        source_type="campus_announcement",
                        external_job_id=ext_id,
                        url=detail_url,
                        raw_title=title,
                        raw_content="\n".join(lines),
                        content_is_html=False,
                        company_name=corp,
                        degree_requirement=edu,
                        published_at=pub_utc,
                        crawled_at=crawled_at,
                        raw_payload={
                            "structured_list_record": True,
                            "school_name": self.school.school_name,
                            "major": major,
                            "endTime": end_raw,
                        },
                    )
                )
                if len(items) >= limit:
                    break
            if new_on_page == 0:
                break
            if self.detail_delay_seconds > 0:
                time.sleep(self.detail_delay_seconds)

        status = "ok" if items or (failed_count == 0) else "failed"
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

    def fetch(
        self,
        *,
        limit: int = 20,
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
        try:
            if self.school.template == "frontpage_json":
                return self._fetch_frontpage_json(
                    http, limit=limit, known_external_ids=known
                )
            return self._fetch_cqbys(http, limit=limit, known_external_ids=known)
        finally:
            if own_client:
                http.close()


def build_university_scrapers(
    config_path: Path = DEFAULT_SCHOOLS_CONFIG_PATH,
    *,
    detail_delay_seconds: float = 0.15,
    max_pages: int = 3,
) -> list[YunjiuyeCampusScraper]:
    return [
        YunjiuyeCampusScraper(
            school=sc,
            detail_delay_seconds=detail_delay_seconds,
            max_pages=max_pages,
        )
        for sc in load_university_configs(config_path)
    ]
