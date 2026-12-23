"""Deterministic outbound PII sanitizer & resume skill extractor.

Red Line:
- Every resume text snippet MUST pass through `sanitize_pii_text` /
  `build_outbound_resume_text` BEFORE being sent to any external LLM or Embedding API.
- Strips candidate name headers, Chinese mainland mobile numbers, emails, 18-digit
  ID card numbers, WeChat/QQ handles, and precise residential/dormitory addresses,
  replacing them with `[REDACTED]`.
- Preserves technical stack terms (`C++`, `C#`, `.NET`, `Node.js`, `BGE-M3`,
  `LangGraph`) and project/internship descriptions intact.
- NEVER logs raw resume content or PII.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "config" / "skill_taxonomy.json"

REDACTED = "[REDACTED]"

# 1. 18-digit Chinese Resident ID (avoid matching 18-digit timestamps/hashes via boundaries)
_ID_CARD_RE = re.compile(
    r"(?<![0-9A-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx](?![0-9A-Za-z])"
)

# 2. Email addresses
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# 3. Chinese mainland mobile phone numbers (+86 optional, spaces/hyphens allowed)
_MOBILE_RE = re.compile(
    r"(?<!\d)(?:\+?86[\s\-]?)?1[3-9]\d[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)"
)

# 4. WeChat / QQ labeled handles
_SOCIAL_HANDLE_RE = re.compile(
    r"(?P<prefix>(?:微信号?|WeChat|vx|VX|QQ号?)\s*[:：=]?\s*)(?P<val>[A-Za-z0-9_\-]{5,24})",
    re.IGNORECASE,
)

# 5. Labeled name fields (Chinese / English)
_LABELED_NAME_RE = re.compile(
    r"(?P<prefix>(?:姓\s*名|Candidate|Full\s*Name|Name)\s*[:：]\s*)"
    r"(?P<val>[\u4e00-\u9fa5·]{2,8}|[A-Za-z][A-Za-z\s.\-]{1,35}?)(?=\s*(?:\||｜|,|，|/|电话|手机|邮箱|Email|Phone|$))",
    re.IGNORECASE,
)

# 6. First-line header heuristic: leading 2-4 Chinese chars before pipe/contact info
_HEADER_LEADING_NAME_RE = re.compile(
    r"^\s*(?P<name>[\u4e00-\u9fa5]{2,4})(?=\s*(?:\||｜)\s*(?:\[REDACTED\]|1[3-9]\d|男|女|\d{2}岁|本科|硕士|电话|邮箱|@))",
)

# 7. Labeled residential / dormitory address
_LABELED_ADDR_RE = re.compile(
    r"(?P<prefix>(?:家庭住址|现居地|居住地址|通讯地址|联系地址|宿舍地址|住址|地址|Address)\s*[:：]\s*)(?P<val>[^\n]+)",
    re.IGNORECASE,
)

# 8. Unlabeled fine-grained street / building / room address
_FINE_ADDR_RE = re.compile(
    r"(?:[\u4e00-\u9fa5]{2,6}(?:省|市|区|县))*"
    r"[\u4e00-\u9fa5]{2,12}(?:路|街|大道|巷|小区|苑|花园|公寓|园区|宿舍)"
    r"(?:\d+号)?(?:[\u4e00-\u9fa5A-Za-z0-9\-]*(?:\d+栋|\d+幢|\d+单元|\d+楼|\d+室|寝室)){1,4}",
)

DEFAULT_ALLOWED_SECTIONS: tuple[str, ...] = (
    "education",
    "skills",
    "projects",
    "internships",
    "awards",
    "campus",
    "other",
)


def sanitize_pii_text(text: str) -> str:
    """Deterministically scrub PII from resume text while preserving technical content."""
    if not text:
        return ""

    out = _ID_CARD_RE.sub(REDACTED, text)
    out = _EMAIL_RE.sub(REDACTED, out)
    out = _MOBILE_RE.sub(REDACTED, out)
    out = _SOCIAL_HANDLE_RE.sub(lambda m: f"{m.group('prefix')}{REDACTED}", out)
    out = _LABELED_NAME_RE.sub(lambda m: f"{m.group('prefix')}{REDACTED}", out)
    out = _LABELED_ADDR_RE.sub(lambda m: f"{m.group('prefix')}{REDACTED}", out)
    out = _FINE_ADDR_RE.sub(REDACTED, out)
    out = _HEADER_LEADING_NAME_RE.sub(REDACTED, out)
    return out


def sanitize_resume_chunks(
    chunks: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Return a deep-sanitized copy of `resume_chunks` safe for storage & outbound APIs."""
    sanitized: list[dict[str, str]] = []
    for chunk in chunks:
        sanitized.append(
            {
                "chunk_id": str(chunk["chunk_id"]),
                "section": str(chunk.get("section", "summary")),
                "text": sanitize_pii_text(str(chunk["text"])),
            }
        )
    return sanitized


def build_outbound_resume_text(
    chunks: Sequence[Mapping[str, Any]],
    *,
    allowed_sections: Iterable[str] = DEFAULT_ALLOWED_SECTIONS,
) -> str:
    """Construct outbound-safe text strictly from allowlisted non-PII resume sections."""
    allowed = set(allowed_sections)
    lines: list[str] = []
    for chunk in chunks:
        sec = str(chunk.get("section", "summary"))
        if sec not in allowed:
            continue
        cleaned = sanitize_pii_text(str(chunk.get("text", ""))).strip()
        if cleaned:
            lines.append(f"[{sec}] {cleaned}")

    # Fallback: if a short/unheaded resume only populated `summary`, still sanitize it
    if not lines:
        for chunk in chunks:
            cleaned = sanitize_pii_text(str(chunk.get("text", ""))).strip()
            if cleaned:
                lines.append(cleaned)

    return "\n".join(lines)


_DEFAULT_TAXONOMY_KEY = str(DEFAULT_TAXONOMY_PATH.resolve())
_TAXONOMY_STAT_TTL_SECONDS = 5.0
_SKILL_TAXONOMY_CACHE: dict[
    str,
    tuple[float, float | None, dict[str, str], list[str], dict[str, re.Pattern[str]]],
] = {}


def _load_skill_taxonomy_bundle(
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
) -> tuple[dict[str, str], list[str], dict[str, re.Pattern[str]]]:
    """Load and `mtime`-cache skill alias map, sorted keys, and boundary patterns."""
    key = (
        _DEFAULT_TAXONOMY_KEY
        if taxonomy_path is DEFAULT_TAXONOMY_PATH
        else str(taxonomy_path.resolve())
    )
    now_mono = time.monotonic()
    cached = _SKILL_TAXONOMY_CACHE.get(key)
    if cached is not None and (now_mono - cached[0]) < _TAXONOMY_STAT_TTL_SECONDS:
        return cached[2], cached[3], cached[4]

    mtime = taxonomy_path.stat().st_mtime if taxonomy_path.exists() else None
    if cached is not None and cached[1] == mtime:
        _SKILL_TAXONOMY_CACHE[key] = (now_mono, mtime, cached[2], cached[3], cached[4])
        return cached[2], cached[3], cached[4]

    if not taxonomy_path.exists():
        _SKILL_TAXONOMY_CACHE[key] = (now_mono, None, {}, [], {})
        return {}, [], {}

    data = json.loads(taxonomy_path.read_text(encoding="utf-8"))
    alias_map: dict[str, str] = {}
    for item in data.get("skills", []):
        canonical = str(item.get("canonical") or "").strip()
        if not canonical:
            continue
        alias_map[canonical.lower()] = canonical
        for alias in item.get("aliases", []):
            a_str = str(alias).strip()
            if a_str:
                alias_map.setdefault(a_str.lower(), canonical)

    # Sort longest-first so e.g. `C++` / `C#` / `JavaScript` precede `C` / `Java`
    sorted_keys = sorted(alias_map.keys(), key=len, reverse=True)
    boundary_patterns: dict[str, re.Pattern[str]] = {}
    for term in sorted_keys:
        need_prefix = term[0].isascii() and term[0].isalnum()
        need_suffix = term[-1].isascii() and term[-1].isalnum()
        if need_prefix or need_suffix:
            escaped = re.escape(term)
            prefix = r"(?<![A-Za-z0-9_])" if need_prefix else ""
            suffix = r"(?![A-Za-z0-9_+.#])" if need_suffix else ""
            boundary_patterns[term] = re.compile(
                f"{prefix}{escaped}{suffix}", flags=re.IGNORECASE
            )

    _SKILL_TAXONOMY_CACHE[key] = (now_mono, mtime, alias_map, sorted_keys, boundary_patterns)
    return alias_map, sorted_keys, boundary_patterns


def load_skill_alias_map(
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
) -> tuple[dict[str, str], list[str]]:
    """Load lowercase alias/canonical -> canonical skill map from external taxonomy (mtime-cached)."""
    alias_map, sorted_keys, _ = _load_skill_taxonomy_bundle(taxonomy_path)
    return alias_map, sorted_keys


def extract_resume_skills(
    text: str,
    *,
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
) -> list[str]:
    """Deterministically extract canonical skill names via C-level substring pre-filter + boundary regex."""
    if not text:
        return []
    alias_map, sorted_keys, boundary_patterns = _load_skill_taxonomy_bundle(taxonomy_path)
    if not sorted_keys:
        return []

    text_low = text.lower()
    found: list[str] = []
    seen: set[str] = set()
    for term in sorted_keys:
        if term not in text_low:
            continue
        canonical = alias_map[term]
        if canonical in seen:
            continue
        pat = boundary_patterns.get(term)
        if pat is not None and pat.search(text) is None:
            continue
        seen.add(canonical)
        found.append(canonical)
    return found
