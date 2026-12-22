"""Deterministic outbound PII scrubbing, anti-fabrication checks, and jargon guardrails."""

from __future__ import annotations

import re

from backend.app.models.user import UserProfile
from backend.app.services.pii_sanitizer import (
    REDACTED,
    extract_resume_skills,
    load_skill_alias_map,
    sanitize_pii_text,
)

PLACEHOLDER_NAME = "{{CANDIDATE_NAME}}"
PLACEHOLDER_EMAIL = "{{CONTACT_EMAIL}}"
PLACEHOLDER_PHONE = "{{CONTACT_PHONE}}"

_METRIC_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(%|％|倍|万|亿|千|ms|秒|qps|tps|k|m|gb|tb|人|次|个|篇|项)",
    re.IGNORECASE,
)

_JARGON_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bS_base\b", re.IGNORECASE), "综合匹配分"),
    (re.compile(r"\bS_semantic\b", re.IGNORECASE), "语义匹配度"),
    (re.compile(r"\bS_skill\b", re.IGNORECASE), "技能匹配度"),
    (re.compile(r"\bS_preference\b", re.IGNORECASE), "意向匹配度"),
    (re.compile(r"\bTier\s*[123]\b", re.IGNORECASE), "原文核验"),
    (re.compile(r"\bchunk_id\b", re.IGNORECASE), "段落编号"),
    (re.compile(r"\bdescription_chunks\b", re.IGNORECASE), "岗位原文"),
    (re.compile(r"\bresume_chunks\b", re.IGNORECASE), "简历片段"),
    (re.compile(r"\bSilence\s*Gate\b", re.IGNORECASE), "共性短板提醒"),
    (re.compile(r"录用概率"), "匹配参考分"),
    (re.compile(r"通过概率"), "匹配参考分"),
)


def _replace_exact_contact_fields(
    text: str,
    user: UserProfile | None,
    *,
    name_repl: str,
    email_repl: str,
    phone_repl: str,
) -> str:
    if not text or user is None:
        return text
    out = text
    # Scrub exact isolated contact-card values first so they never leave the backend.
    for val, repl in (
        (user.contact_email, email_repl),
        (user.contact_phone, phone_repl),
        (user.contact_name, name_repl),
    ):
        cleaned = (val or "").strip()
        if cleaned:
            out = out.replace(cleaned, repl)
    return out


def sanitize_outbound_text(text: str, user: UserProfile | None = None) -> str:
    """Scrub user contact card fields and general PII before sending ANY text to LLMs."""
    if not text:
        return ""
    scrubbed = _replace_exact_contact_fields(
        text,
        user,
        name_repl=REDACTED,
        email_repl=REDACTED,
        phone_repl=REDACTED,
    )
    return sanitize_pii_text(scrubbed)


def sanitize_for_cover_letter_polish(
    draft_text: str,
    user: UserProfile | None = None,
) -> str:
    """Reverse-replace real contact info back to placeholders before secondary AI polishing."""
    if not draft_text:
        return ""
    replaced = _replace_exact_contact_fields(
        draft_text,
        user,
        name_repl=PLACEHOLDER_NAME,
        email_repl=PLACEHOLDER_EMAIL,
        phone_repl=PLACEHOLDER_PHONE,
    )
    return sanitize_pii_text(replaced)


def enforce_cover_letter_placeholders(
    body: str,
    user: UserProfile | None = None,
) -> tuple[str, list[str]]:
    """Guarantee cover letter contains zero leaked PII and uses local re-hydration placeholders."""
    cleaned = sanitize_for_cover_letter_polish(body or "", user).strip()
    cleaned = sanitize_user_facing_jargon(cleaned)

    used: list[str] = []
    for ph in (PLACEHOLDER_NAME, PLACEHOLDER_EMAIL, PLACEHOLDER_PHONE):
        if ph in cleaned:
            used.append(ph)

    # Ensure core placeholders are always present for browser-side local re-hydration.
    missing_signoff: list[str] = []
    if PLACEHOLDER_NAME not in cleaned:
        missing_signoff.append(PLACEHOLDER_NAME)
        used.append(PLACEHOLDER_NAME)
    if PLACEHOLDER_EMAIL not in cleaned:
        missing_signoff.append(f"邮箱：{PLACEHOLDER_EMAIL}")
        used.append(PLACEHOLDER_EMAIL)
    if PLACEHOLDER_PHONE not in cleaned:
        missing_signoff.append(f"电话：{PLACEHOLDER_PHONE}")
        used.append(PLACEHOLDER_PHONE)

    if missing_signoff:
        signoff = "\n".join(missing_signoff)
        cleaned = f"{cleaned}\n\n此致\n敬礼！\n{signoff}"

    # Preserve deterministic order without duplicates
    ordered = [
        ph
        for ph in (PLACEHOLDER_NAME, PLACEHOLDER_EMAIL, PLACEHOLDER_PHONE)
        if ph in used
    ]
    return cleaned, ordered


def _extract_normalized_metrics(text: str) -> set[str]:
    found: set[str] = set()
    for match in _METRIC_RE.finditer(text or ""):
        num, unit = match.group(1), match.group(2).lower()
        if unit == "％":
            unit = "%"
        if num.endswith(".0"):
            num = num[:-2]
        found.add(f"{num}{unit}")
    return found


def _extract_literal_taxonomy_terms(text: str) -> dict[str, str]:
    """Extract exact taxonomy terms (canonical + aliases) found literally in `text`."""
    if not text:
        return {}
    _, sorted_keys = load_skill_alias_map()
    if not sorted_keys:
        return {}
    found: dict[str, str] = {}
    for term in sorted_keys:
        escaped = re.escape(term)
        prefix = r"(?<![A-Za-z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
        suffix = (
            r"(?![A-Za-z0-9_+.#])"
            if term[-1].isascii() and term[-1].isalnum()
            else ""
        )
        match = re.search(f"{prefix}{escaped}{suffix}", text, flags=re.IGNORECASE)
        if match:
            found[term.lower()] = match.group(0)
    return found


def validate_resume_rewrite_no_fabrication(
    original_resume_text: str,
    suggested_text: str,
) -> tuple[bool, list[str]]:
    """Deterministically reject fabricated core tech skills, aliases, or quantitative metrics.

    Checks both canonical skill names AND literal taxonomy terms/aliases so e.g.
    `Docker` in the original resume cannot justify hallucinating `Kubernetes`.
    Any numeric metric appearing in `suggested_text` that is NOT grounded in
    `original_resume_text` is also returned in `blocked_terms`.
    """
    orig_skills = {s.lower(): s for s in extract_resume_skills(original_resume_text)}
    sugg_skills = extract_resume_skills(suggested_text)

    blocked: list[str] = []
    seen_lower: set[str] = set()

    for skill in sugg_skills:
        low = skill.lower()
        if low not in orig_skills and low not in seen_lower:
            seen_lower.add(low)
            blocked.append(skill)

    # Literal alias check catches distinct tools grouped under one canonical entry (e.g. Docker vs Kubernetes)
    orig_literals = _extract_literal_taxonomy_terms(original_resume_text)
    sugg_literals = _extract_literal_taxonomy_terms(suggested_text)
    for term_low, display_term in sugg_literals.items():
        if term_low not in orig_literals and term_low not in seen_lower:
            seen_lower.add(term_low)
            blocked.append(display_term)

    orig_metrics = _extract_normalized_metrics(original_resume_text)
    sugg_metrics = _extract_normalized_metrics(suggested_text)
    for metric in sorted(sugg_metrics):
        if metric not in orig_metrics and metric not in seen_lower:
            seen_lower.add(metric)
            blocked.append(metric)

    return len(blocked) == 0, blocked


def sanitize_user_facing_jargon(text: str) -> str:
    """Replace any accidental internal developer jargon with natural Chinese copy."""
    if not text:
        return ""
    out = text
    for pattern, repl in _JARGON_REPLACEMENTS:
        out = pattern.sub(repl, out)
    return out
