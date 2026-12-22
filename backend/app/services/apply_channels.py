"""Deterministic regex extractor for job application URLs, HR emails, and source links."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

_URL_RE = re.compile(
    r"https?://[^\s<>\"'\]\)）}，。、；;！？!]+",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)
_STATIC_ASSET_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".webp",
        ".bmp",
        ".ico",
        ".tiff",
        ".css",
        ".js",
        ".mjs",
        ".map",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".otf",
        ".mp4",
        ".mp3",
        ".avi",
        ".mov",
    }
)
_TRAILING_PUNCT = ".,;:!?)]}》」』\"'"


class ApplyChannels(BaseModel):
    """Structured application links & HR contacts extracted deterministically from JD."""

    apply_urls: list[str] = Field(default_factory=list)
    apply_emails: list[str] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)


def _is_static_asset_url(url: str) -> bool:
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return True
    path_lower = parsed.path.lower()
    return any(path_lower.endswith(ext) for ext in _STATIC_ASSET_EXTENSIONS)


def extract_apply_channels(
    *,
    description_clean: str | None,
    description_chunks: Sequence[dict[str, Any]] | None = None,
    source_urls: Sequence[str] | None = None,
) -> ApplyChannels:
    """Extract apply URLs (excluding static/image assets), HR emails, and source URLs."""
    text_parts: list[str] = []
    if description_clean:
        text_parts.append(description_clean)
    for ch in description_chunks or []:
        if isinstance(ch, dict) and ch.get("text"):
            text_parts.append(str(ch["text"]))
    corpus = "\n".join(text_parts)

    apply_urls: list[str] = []
    seen_urls: set[str] = set()
    for raw_url in _URL_RE.findall(corpus):
        cleaned = raw_url.rstrip(_TRAILING_PUNCT)
        if not cleaned or _is_static_asset_url(cleaned):
            continue
        if cleaned not in seen_urls:
            seen_urls.add(cleaned)
            apply_urls.append(cleaned)

    apply_emails: list[str] = []
    seen_emails: set[str] = set()
    for raw_email in _EMAIL_RE.findall(corpus):
        email_lower = raw_email.lower()
        if email_lower not in seen_emails:
            seen_emails.add(email_lower)
            apply_emails.append(raw_email)

    dedup_sources: list[str] = []
    seen_src: set[str] = set()
    for src_u in source_urls or []:
        cleaned_src = str(src_u).strip()
        if cleaned_src and cleaned_src not in seen_src:
            seen_src.add(cleaned_src)
            dedup_sources.append(cleaned_src)

    return ApplyChannels(
        apply_urls=apply_urls,
        apply_emails=apply_emails,
        source_urls=dedup_sources,
    )
