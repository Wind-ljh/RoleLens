#!/usr/bin/env python3
"""Stage 1 Smoke Test: Probe SWU Career Portal & V2EX Jobs API.

Strictly uses httpx + BeautifulSoup4/lxml + Python stdlib (no Playwright,
no login bypass, no fabricated data).
Checks HTTP status codes, redirect chains, ETag / Last-Modified headers
(including 304 conditional GET support), inline zlib/base64 hydration vs XHR,
and saves real samples under data/raw_samples/.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from worker.pipelines.cleaner import clean_html_to_text  # noqa: E402

RAW_SAMPLES_DIR = ROOT_DIR / "data" / "raw_samples"

DEFAULT_HEADERS = {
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

SWU_TARGETS = [
    ("swu_campus", "https://swu.cqbys.com/campus"),
    ("swu_job", "https://swu.cqbys.com/job"),
    (
        "swu_job_public_search",
        "https://swu.cqbys.com/job/search/d_category%5B0%5D/0/d_category%5B1%5D/100",
    ),
    ("swu_ncss_fallback", "https://swu.ncss.cn/"),
]

V2EX_API_URL = "https://www.v2ex.com/api/topics/show.json?node_name=jobs"

# Matches any jQuery selector/method wrapping Base64.decode(unzip("...").substr(n1)).substr(n2)
GENERIC_UNZIP_RE = re.compile(
    r'(?:\$\(["\'](?P<selector>[^"\']+)["\']\)[^{]*\{[^{}]*?)?'
    r'Base64\.decode\(\s*unzip\(\s*["\'](?P<b64>[^"\']+)["\']\s*\)'
    r"\.substr\(\s*(?P<s1>\d+)\s*\)\s*\)\.substr\(\s*(?P<s2>\d+)\s*\)",
    re.DOTALL,
)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def decode_cqbys_inline_sections(html: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Expand cqbys inline zlib+base64 blocks embedded in public HTML responses."""
    decoded_meta: list[dict[str, Any]] = []
    decoded_fragments: list[str] = []
    expanded_html = html

    for idx, match in enumerate(GENERIC_UNZIP_RE.finditer(html)):
        try:
            selector = match.group("selector") or f"#hydrated_{idx}"
            b64_payload = match.group("b64")
            s1 = int(match.group("s1"))
            s2 = int(match.group("s2"))
            unzipped = zlib.decompress(base64.b64decode(b64_payload)).decode("utf-8", "replace")
            inner_html = base64.b64decode(unzipped[s1:]).decode("utf-8", "replace")[s2:]
            decoded_fragments.append(inner_html)
            decoded_meta.append(
                {
                    "selector": selector,
                    "decoded_html_length": len(inner_html),
                }
            )
            if selector.startswith("#"):
                target_id = selector[1:]
                section_pattern = re.compile(
                    rf'<(?:section|div)[^>]*id=["\']{re.escape(target_id)}["\'][^>]*>.*?</(?:section|div)>',
                    re.DOTALL | re.IGNORECASE,
                )
                expanded_html = section_pattern.sub(
                    lambda _, h=inner_html, tid=target_id: f'<div id="{tid}" data-hydrated="true">{h}</div>',
                    expanded_html,
                    count=1,
                )
        except Exception as exc:  # noqa: BLE001
            decoded_meta.append({"error": f"{type(exc).__name__}: {exc}"})

    return expanded_html, decoded_meta, decoded_fragments


def probe_http_endpoint(
    client: httpx.Client, url: str
) -> tuple[dict[str, Any], httpx.Response | None]:
    """Fetch URL and test ETag / Last-Modified conditional request behavior."""
    meta: dict[str, Any] = {
        "requested_url": url,
        "final_url": None,
        "status_code": None,
        "content_type": None,
        "content_length_chars": 0,
        "etag": None,
        "last_modified": None,
        "cache_control": None,
        "server": None,
        "conditional_304_supported": False,
        "conditional_status_code": None,
        "redirect_history": [],
        "redirected_to_login": False,
        "error": None,
    }
    try:
        resp = client.get(url, follow_redirects=True)
        final_url = str(resp.url)
        meta["final_url"] = final_url
        meta["status_code"] = resp.status_code
        meta["content_type"] = resp.headers.get("content-type")
        meta["content_length_chars"] = len(resp.text)
        meta["etag"] = resp.headers.get("etag")
        meta["last_modified"] = resp.headers.get("last-modified")
        meta["cache_control"] = resp.headers.get("cache-control")
        meta["server"] = resp.headers.get("server")
        meta["redirect_history"] = [
            {"status_code": r.status_code, "url": str(r.url)} for r in resp.history
        ]
        meta["redirected_to_login"] = any(
            kw in final_url.lower() for kw in ("/login", "/user/student", "signin")
        )

        cond_headers: dict[str, str] = {}
        if meta["etag"]:
            cond_headers["If-None-Match"] = meta["etag"]
        if meta["last_modified"]:
            cond_headers["If-Modified-Since"] = meta["last_modified"]

        if cond_headers and resp.status_code == 200:
            cond_resp = client.get(final_url, headers=cond_headers, follow_redirects=True)
            meta["conditional_status_code"] = cond_resp.status_code
            meta["conditional_304_supported"] = cond_resp.status_code == 304

        return meta, resp
    except Exception as exc:  # noqa: BLE001
        meta["error"] = f"{type(exc).__name__}: {exc}"
        return meta, None


def inspect_and_extract_swu_html(
    raw_html: str,
    base_url: str,
    page_tag: str,
    redirected_to_login: bool,
    limit: int = 20,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Analyze SWU HTML structure and extract real announcement or job cards."""
    expanded_html, hydrated_blocks, _ = decode_cqbys_inline_sections(raw_html)
    soup = BeautifulSoup(expanded_html, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else ""

    inline_scripts = "\n".join(
        s.get_text() for s in soup.find_all("script") if not s.get("src")
    )
    xhr_endpoints = sorted(
        set(
            re.findall(
                r'["\']((?:/student/api|/student/m/api|/api|/campus/index|/job/search)[^"\']*)["\']',
                inline_scripts,
            )
        )
    )[:20]

    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    if not redirected_to_login:
        detail_re = re.compile(r"/(?:campus|job|teachin|jobfair)/view/id/(\d+)", re.IGNORECASE)

        # Pattern 1: /campus announcement list (ul.infoList)
        for ul in soup.select("ul.infoList"):
            anchor = ul.find("a", href=detail_re)
            if not anchor:
                continue
            href = anchor["href"].strip()
            abs_url = urljoin(base_url, href)
            if abs_url in seen_urls:
                continue
            id_match = detail_re.search(href)
            lis = [li.get_text(" ", strip=True) for li in ul.find_all("li")]
            seen_urls.add(abs_url)
            items.append(
                {
                    "source_name": "swu_cqbys",
                    "channel": page_tag,
                    "external_job_id": id_match.group(1) if id_match else None,
                    "title": anchor.get_text(" ", strip=True),
                    "company": None,
                    "salary_raw": None,
                    "location_raw": None,
                    "job_type_raw": "校园招聘公告",
                    "degree_raw": None,
                    "url": abs_url,
                    "url_hash": sha256_text(abs_url),
                    "published_at_raw": lis[-1] if len(lis) >= 2 else None,
                }
            )
            if len(items) >= limit:
                break

        # Pattern 2: /job/search structured job cards (div.job-box ul.list > li[data-id])
        if not items:
            for card in soup.select("div.job-box ul.list > li[data-id]"):
                job_anchor = card.select_one(".name a[href]")
                if not job_anchor:
                    continue
                href = job_anchor["href"].strip()
                abs_url = urljoin(base_url, href)
                if abs_url in seen_urls:
                    continue
                comp_anchor = card.select_one(".company a")
                pub_span = card.select_one(".name span")
                salary_el = card.select_one(".salary p")
                salary_tags = [
                    li.get_text(" ", strip=True) for li in card.select(".salary ul li")
                ]
                seen_urls.add(abs_url)
                items.append(
                    {
                        "source_name": "swu_cqbys",
                        "channel": page_tag,
                        "external_job_id": card.get("data-id"),
                        "title": job_anchor.get_text(" ", strip=True),
                        "company": comp_anchor.get_text(" ", strip=True) if comp_anchor else None,
                        "salary_raw": salary_el.get_text(" ", strip=True) if salary_el else None,
                        "location_raw": salary_tags[0] if len(salary_tags) >= 1 else None,
                        "job_type_raw": salary_tags[1] if len(salary_tags) >= 2 else None,
                        "degree_raw": salary_tags[2] if len(salary_tags) >= 3 else None,
                        "url": abs_url,
                        "url_hash": sha256_text(abs_url),
                        "published_at_raw": pub_span.get_text(" ", strip=True) if pub_span else None,
                    }
                )
                if len(items) >= limit:
                    break

    diagnostics = {
        "page_title": title,
        "redirected_to_login": redirected_to_login,
        "inline_zlib_base64_blocks": hydrated_blocks,
        "detected_ajax_or_form_routes": xhr_endpoints,
        "extracted_items_count": len(items),
        "delivery_mode": (
            "login_gated_302"
            if redirected_to_login
            else (
                "ssr_with_inline_zlib_base64"
                if hydrated_blocks and items
                else ("xhr_or_jsonp_dynamic" if xhr_endpoints and not items else "static_html")
            )
        ),
    }
    return diagnostics, items


def enrich_swu_detail(
    client: httpx.Client,
    item: dict[str, Any],
    save_snapshot_name: str | None = None,
) -> None:
    """Fetch SWU detail page and inspect whether full JD is public or login-gated."""
    try:
        resp = client.get(item["url"], follow_redirects=True)
        final_url = str(resp.url)
        item["detail_status_code"] = resp.status_code
        item["detail_final_url"] = final_url
        item["detail_redirected_to_login"] = any(
            kw in final_url.lower() for kw in ("/login", "/user/student", "signin")
        )
        if save_snapshot_name and resp.text:
            (RAW_SAMPLES_DIR / save_snapshot_name).write_text(resp.text, encoding="utf-8")

        if resp.status_code != 200 or item["detail_redirected_to_login"]:
            return

        expanded_html, hydrated_blocks, fragments = decode_cqbys_inline_sections(resp.text)
        item["detail_hydrated_blocks"] = len(hydrated_blocks)

        if fragments:
            content_text = clean_html_to_text("\n".join(fragments))
        else:
            soup = BeautifulSoup(expanded_html, "lxml")
            main_node = (
                soup.select_one(".v_news_content, .dm-cont, .detail-content, .infoBox, #mn")
                or soup.body
            )
            content_text = clean_html_to_text(str(main_node)) if main_node else ""

        item["content"] = content_text
        item["content_length"] = len(content_text)
        item["content_hash"] = sha256_text(content_text) if content_text else None
    except Exception as exc:  # noqa: BLE001
        item["detail_error"] = f"{type(exc).__name__}: {exc}"


def normalize_v2ex_topic(topic: dict[str, Any]) -> dict[str, Any]:
    url = str(topic.get("url") or f"https://www.v2ex.com/t/{topic.get('id')}")
    content = str(topic.get("content") or "")
    return {
        "source_name": "v2ex_jobs",
        "external_job_id": str(topic.get("id")) if topic.get("id") is not None else None,
        "title": topic.get("title"),
        "url": url,
        "url_hash": sha256_text(url),
        "content": content,
        "content_rendered": topic.get("content_rendered"),
        "content_hash": sha256_text(content),
        "replies": topic.get("replies"),
        "created": topic.get("created"),
        "created_iso": (
            datetime.fromtimestamp(topic["created"], tz=timezone.utc).isoformat()
            if isinstance(topic.get("created"), (int, float))
            else None
        ),
        "last_modified": topic.get("last_modified"),
        "last_touched": topic.get("last_touched"),
        "member": {
            "id": (topic.get("member") or {}).get("id"),
            "username": (topic.get("member") or {}).get("username"),
        },
        "node": {
            "name": (topic.get("node") or {}).get("name"),
            "title": (topic.get("node") or {}).get("title"),
        },
    }


def main() -> int:
    RAW_SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    summary_report: dict[str, Any] = {
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "sources": {},
    }

    with httpx.Client(headers=DEFAULT_HEADERS, timeout=20.0) as client:
        # 1. Probe SWU Career Portal endpoints
        swu_campus_items: list[dict[str, Any]] = []
        swu_job_search_items: list[dict[str, Any]] = []
        swu_endpoints_report: dict[str, Any] = {}

        for tag, url in SWU_TARGETS:
            print(f"[SWU] Probing {tag}: {url} ...")
            http_meta, resp = probe_http_endpoint(client, url)
            dom_diag: dict[str, Any] = {}
            extracted: list[dict[str, Any]] = []

            if resp is not None and resp.status_code == 200 and resp.text:
                snapshot_path = RAW_SAMPLES_DIR / f"{tag}_snapshot.html"
                snapshot_path.write_text(resp.text, encoding="utf-8")
                dom_diag, extracted = inspect_and_extract_swu_html(
                    resp.text,
                    str(resp.url),
                    page_tag=tag,
                    redirected_to_login=bool(http_meta.get("redirected_to_login")),
                    limit=20,
                )
                if tag == "swu_campus":
                    swu_campus_items = extracted[:20]
                elif tag == "swu_job_public_search":
                    swu_job_search_items = extracted[:20]

            swu_endpoints_report[tag] = {
                "http": http_meta,
                "dom_diagnostics": dom_diag,
            }

        # Enrich all 20 /campus items + probe 1 /job/view detail item to verify detail access
        print(f"[SWU] Enriching {len(swu_campus_items)} /campus detail pages ...")
        for idx, item in enumerate(swu_campus_items):
            snap = "swu_campus_detail_sample.html" if idx == 0 else None
            enrich_swu_detail(client, item, save_snapshot_name=snap)
            if idx < len(swu_campus_items) - 1:
                time.sleep(0.12)

        if swu_job_search_items:
            print("[SWU] Probing 1 /job/view detail page from public job search ...")
            enrich_swu_detail(
                client,
                swu_job_search_items[0],
                save_snapshot_name="swu_job_detail_sample.html",
            )
            (RAW_SAMPLES_DIR / "swu_job_search_samples.json").write_text(
                json.dumps(swu_job_search_items, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        swu_output_path = RAW_SAMPLES_DIR / "swu_samples.json"
        swu_output_path.write_text(
            json.dumps(swu_campus_items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        summary_report["sources"]["swu"] = {
            "endpoints": swu_endpoints_report,
            "campus_detail_first_item_status": (
                {
                    "detail_status_code": swu_campus_items[0].get("detail_status_code"),
                    "detail_redirected_to_login": swu_campus_items[0].get("detail_redirected_to_login"),
                    "detail_hydrated_blocks": swu_campus_items[0].get("detail_hydrated_blocks"),
                    "content_length": swu_campus_items[0].get("content_length"),
                }
                if swu_campus_items
                else None
            ),
            "job_search_detail_first_item_status": (
                {
                    "detail_status_code": swu_job_search_items[0].get("detail_status_code"),
                    "detail_redirected_to_login": swu_job_search_items[0].get("detail_redirected_to_login"),
                    "detail_hydrated_blocks": swu_job_search_items[0].get("detail_hydrated_blocks"),
                    "content_length": swu_job_search_items[0].get("content_length"),
                }
                if swu_job_search_items
                else None
            ),
            "total_saved_campus_samples": len(swu_campus_items),
            "total_saved_job_search_samples": len(swu_job_search_items),
            "samples_file": str(swu_output_path.relative_to(ROOT_DIR)),
        }

        # 2. Probe V2EX Official Jobs JSON API
        print(f"[V2EX] Probing {V2EX_API_URL} ...")
        v2ex_meta, v2ex_resp = probe_http_endpoint(client, V2EX_API_URL)
        v2ex_samples: list[dict[str, Any]] = []
        single_call_count = 0
        pagination_p2_adds_new = False

        if v2ex_resp is not None and v2ex_resp.status_code == 200:
            raw_json = v2ex_resp.json()
            if isinstance(raw_json, list):
                single_call_count = len(raw_json)
                (RAW_SAMPLES_DIR / "v2ex_raw_response.json").write_text(
                    json.dumps(raw_json, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                seen_ids = set()
                for topic in raw_json:
                    if isinstance(topic, dict) and topic.get("id") is not None:
                        seen_ids.add(str(topic["id"]))
                        v2ex_samples.append(normalize_v2ex_topic(topic))

                p2_resp = client.get(f"{V2EX_API_URL}&p=2", follow_redirects=True)
                if p2_resp.status_code == 200 and isinstance(p2_resp.json(), list):
                    for topic in p2_resp.json():
                        if isinstance(topic, dict) and str(topic.get("id")) not in seen_ids:
                            pagination_p2_adds_new = True
                            seen_ids.add(str(topic["id"]))
                            v2ex_samples.append(normalize_v2ex_topic(topic))

        v2ex_output_path = RAW_SAMPLES_DIR / "v2ex_samples.json"
        v2ex_output_path.write_text(
            json.dumps(v2ex_samples[:20], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        summary_report["sources"]["v2ex"] = {
            "http": v2ex_meta,
            "node_api_single_call_count": single_call_count,
            "node_api_supports_p2_pagination": pagination_p2_adds_new,
            "total_saved_samples": len(v2ex_samples[:20]),
            "samples_file": str(v2ex_output_path.relative_to(ROOT_DIR)),
        }

    report_path = RAW_SAMPLES_DIR / "smoke_test_report.json"
    report_path.write_text(
        json.dumps(summary_report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nSmoke test completed. Report written to {report_path.relative_to(ROOT_DIR)}")
    print(f"  - SWU /campus samples saved:     {len(swu_campus_items)}")
    print(f"  - SWU /job/search samples saved: {len(swu_job_search_items)}")
    print(f"  - V2EX API samples saved:        {len(v2ex_samples[:20])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
