"""Incremental change detector based on external_job_id, url_hash, and content_hash.

Deterministically classifies incoming scraped records into:
- 'new': never seen before -> clean, chunk, persist source + v1 version
- 'unchanged': seen before and content_hash identical -> skip cleaning & LLM extraction
- 'content_updated': seen before but content_hash changed -> re-clean, bump version
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal, Mapping
from urllib.parse import urlsplit, urlunsplit

ChangeStatus = Literal["new", "unchanged", "content_updated"]


def normalize_url(url: str) -> str:
    """Canonicalize URL (strip fragment & trailing slash on path) before hashing."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def compute_url_hash(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


def compute_content_hash(raw_content: str) -> str:
    normalized = raw_content.replace("\r\n", "\n").replace("\r", "\n").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ExistingSourceSnapshot:
    """Lightweight existing record state used for incremental comparison."""

    source_platform: str
    external_job_id: str | None
    url_hash: str
    content_hash: str
    current_version: int = 1


@dataclass(frozen=True, slots=True)
class IncomingSourceRecord:
    """Raw scraped posting prior to cleaning/persistence."""

    source_platform: str
    external_job_id: str | None
    url: str
    raw_content: str


@dataclass(frozen=True, slots=True)
class IncrementalDecision:
    """Deterministic change detection outcome."""

    status: ChangeStatus
    external_job_id: str | None
    url_hash: str
    content_hash: str
    previous_content_hash: str | None
    next_version_no: int
    should_reclean: bool
    should_create_version: bool


class IncrementalChangeDetector:
    """Evaluates whether an incoming posting is new, unchanged, or content_updated."""

    def __init__(
        self,
        existing_records: list[ExistingSourceSnapshot] | tuple[ExistingSourceSnapshot, ...] = (),
    ) -> None:
        self._by_ext_id: dict[tuple[str, str], ExistingSourceSnapshot] = {}
        self._by_url_hash: dict[tuple[str, str], ExistingSourceSnapshot] = {}
        for rec in existing_records:
            self.register(rec)

    def register(self, snapshot: ExistingSourceSnapshot) -> None:
        if snapshot.external_job_id:
            self._by_ext_id[(snapshot.source_platform, snapshot.external_job_id)] = snapshot
        self._by_url_hash[(snapshot.source_platform, snapshot.url_hash)] = snapshot

    def lookup(
        self,
        source_platform: str,
        external_job_id: str | None,
        url_hash: str,
    ) -> ExistingSourceSnapshot | None:
        if external_job_id:
            found = self._by_ext_id.get((source_platform, external_job_id))
            if found is not None:
                return found
        return self._by_url_hash.get((source_platform, url_hash))

    def detect(self, incoming: IncomingSourceRecord) -> IncrementalDecision:
        url_hash = compute_url_hash(incoming.url)
        content_hash = compute_content_hash(incoming.raw_content)
        existing = self.lookup(
            incoming.source_platform, incoming.external_job_id, url_hash
        )

        if existing is None:
            return IncrementalDecision(
                status="new",
                external_job_id=incoming.external_job_id,
                url_hash=url_hash,
                content_hash=content_hash,
                previous_content_hash=None,
                next_version_no=1,
                should_reclean=True,
                should_create_version=True,
            )

        if existing.content_hash == content_hash:
            return IncrementalDecision(
                status="unchanged",
                external_job_id=incoming.external_job_id or existing.external_job_id,
                url_hash=url_hash,
                content_hash=content_hash,
                previous_content_hash=existing.content_hash,
                next_version_no=existing.current_version,
                should_reclean=False,
                should_create_version=False,
            )

        return IncrementalDecision(
            status="content_updated",
            external_job_id=incoming.external_job_id or existing.external_job_id,
            url_hash=url_hash,
            content_hash=content_hash,
            previous_content_hash=existing.content_hash,
            next_version_no=existing.current_version + 1,
            should_reclean=True,
            should_create_version=True,
        )

    @classmethod
    def from_mappings(
        cls, rows: list[Mapping[str, object]]
    ) -> IncrementalChangeDetector:
        snapshots = [
            ExistingSourceSnapshot(
                source_platform=str(r["source_platform"]),
                external_job_id=str(r["external_job_id"]) if r.get("external_job_id") else None,
                url_hash=str(r["url_hash"]),
                content_hash=str(r["content_hash"]),
                current_version=int(r.get("current_version", 1)),  # type: ignore[arg-type]
            )
            for r in rows
        ]
        return cls(snapshots)
