#!/usr/bin/env python3
"""Quick non-blocking probe of SWU NCSS public internships JSON/JSONP endpoint."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
RAW_SAMPLES_DIR = ROOT_DIR / "data" / "raw_samples"
REPORT_PATH = RAW_SAMPLES_DIR / "smoke_test_report.json"

TARGET_URL = "https://swu.ncss.cn/student/api/zeyuanhome/internships/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://swu.ncss.cn/",
    "Accept": "*/*",
}


def parse_json_or_jsonp(text: str) -> Any:
    stripped = text.strip()
    m = re.match(r"^[a-zA-Z0-9_$]+\((.*)\)\s*;?$", stripped, re.DOTALL)
    payload = m.group(1) if m else stripped
    return json.loads(payload)


def main() -> int:
    probe_result: dict[str, Any] = {
        "probed_at_utc": datetime.now(timezone.utc).isoformat(),
        "endpoint_url": TARGET_URL,
        "status_code": None,
        "is_public_without_login": False,
        "returned_items_count": 0,
        "sample_item": None,
        "note": None,
    }
    try:
        with httpx.Client(headers=HEADERS, timeout=12.0, follow_redirects=True) as client:
            resp = client.get(TARGET_URL, params={"callback": "jQueryProbe"})
            probe_result["status_code"] = resp.status_code
            probe_result["final_url"] = str(resp.url)
            probe_result["content_type"] = resp.headers.get("content-type")
            if resp.status_code == 200:
                data = parse_json_or_jsonp(resp.text)
                flag = data.get("flag") if isinstance(data, dict) else None
                job_list = ((data.get("data") or {}).get("list") or []) if isinstance(data, dict) else []
                probe_result["flag"] = flag
                probe_result["returned_items_count"] = len(job_list)
                probe_result["is_public_without_login"] = bool(flag and len(job_list) > 0)
                if job_list:
                    probe_result["sample_item"] = job_list[0]
                    (RAW_SAMPLES_DIR / "ncss_internships_probe.json").write_text(
                        json.dumps(job_list, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                probe_result["note"] = (
                    f"Public JSONP available ({len(job_list)} items returned)"
                    if probe_result["is_public_without_login"]
                    else "Endpoint responded 200 but returned empty or non-public flag"
                )
    except Exception as exc:  # noqa: BLE001
        probe_result["note"] = f"Skipped due to error/restriction: {type(exc).__name__}: {exc}"

    if REPORT_PATH.exists():
        report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    else:
        report = {"sources": {}}
    report.setdefault("sources", {})["swu_ncss_internships_api"] = probe_result
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(probe_result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
