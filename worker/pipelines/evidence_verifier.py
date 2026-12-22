"""Deterministic 3-Tier EvidenceVerifier operating on immutable description_chunks.

Verification Rules (Architectural Red Line):
- All spans are half-open character intervals `[start_offset, end_offset)` on original `chunk["text"]`.
- Tier 1 (Exact Match): exact substring hit -> `status="verified"`, `method="exact_match"`.
- Tier 2 (Normalized Match): whitespace collapse + fullwidth/halfwidth punctuation
  normalization with an exact character index map back to original offsets
  -> `status="verified"`, `method="normalized_match"`.
- Tier 3 (Fuzzy Span Alignment): `rapidfuzz.fuzz.partial_ratio_alignment` auxiliary
  localization ONLY. Even at high scores, Tier 3 MUST NEVER be marked `verified`;
  it can ONLY emit `status="needs_review"`, and corresponding hard requirements
  cannot act as active filter thresholds (`effective_value=None`).
- Miss -> `status="unverified"`, `method="not_found"`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from rapidfuzz import fuzz

from backend.app.schemas.extraction import (
    EvidenceVerification,
    LLMJDExtractionOutput,
    VerifiedHardRequirements,
    VerifiedIntRequirement,
    VerifiedJDExtractionResult,
    VerifiedSkillItem,
    VerifiedStringRequirement,
)

# Explicit fullwidth / Chinese -> halfwidth ASCII punctuation normalization table
_PUNCT_MAP: dict[str, str] = {
    "，": ",",
    "。": ".",
    "：": ":",
    "；": ";",
    "（": "(",
    "）": ")",
    "【": "[",
    "】": "]",
    "！": "!",
    "？": "?",
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "、": ",",
    "—": "-",
    "–": "-",
    "－": "-",
    "～": "~",
    "／": "/",
    "＆": "&",
    "＋": "+",
    "％": "%",
    "＝": "=",
    "＜": "<",
    "＞": ">",
    "《": "<",
    "》": ">",
    "·": ".",
    "\u3000": " ",
    "\xa0": " ",
}


def _normalize_char(ch: str) -> str:
    if ch in _PUNCT_MAP:
        return _PUNCT_MAP[ch]
    code = ord(ch)
    # Fullwidth ASCII range U+FF01..U+FF5E -> U+0021..U+007E
    if 0xFF01 <= code <= 0xFF5E:
        return chr(code - 0xFEE0)
    return ch


def normalize_with_offset_map(text: str) -> tuple[str, list[int], list[int]]:
    """Normalize punctuation & collapse whitespace while tracking original char spans.

    For every character index `k` in `normalized_text`:
    - `orig_starts[k]` is the inclusive start index in `text`
    - `orig_ends[k]` is the exclusive end index in `text`
    Therefore any normalized slice `[n_start, n_end)` maps cleanly back to
    original half-open slice `[orig_starts[n_start], orig_ends[n_end - 1])`.
    """
    norm_chars: list[str] = []
    orig_starts: list[int] = []
    orig_ends: list[int] = []

    i = 0
    n = len(text)
    while i < n:
        ch = _normalize_char(text[i])
        if ch.isspace():
            run_start = i
            while i < n and _normalize_char(text[i]).isspace():
                i += 1
            # Trim leading whitespace; collapse internal whitespace runs to single space
            if norm_chars:
                norm_chars.append(" ")
                orig_starts.append(run_start)
                orig_ends.append(i)
        else:
            norm_chars.append(ch)
            orig_starts.append(i)
            orig_ends.append(i + 1)
            i += 1

    # Strip trailing collapsed space if present
    while norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        orig_starts.pop()
        orig_ends.pop()

    return "".join(norm_chars), orig_starts, orig_ends


class EvidenceVerifier:
    """Deterministic 3-tier evidence span verifier."""

    def __init__(self, fuzzy_threshold: float = 78.0) -> None:
        self.fuzzy_threshold = fuzzy_threshold

    def verify_quote(
        self,
        chunks: Sequence[Mapping[str, Any]],
        chunk_id: str,
        quote: str,
    ) -> EvidenceVerification:
        """Verify a single cited quote against the target chunk text."""
        chunk_map = {str(c["chunk_id"]): str(c["text"]) for c in chunks}
        chunk_text = chunk_map.get(chunk_id)
        if not chunk_text or not quote or not quote.strip():
            return EvidenceVerification(
                status="unverified",
                method="not_found",
                tier=None,
                chunk_id=chunk_id if chunk_text is not None else None,
            )

        # -----------------------------------------------------------------
        # Tier 1: Exact substring match on original chunk["text"]
        # -----------------------------------------------------------------
        exact_idx = chunk_text.find(quote)
        if exact_idx != -1:
            end_idx = exact_idx + len(quote)
            return EvidenceVerification(
                status="verified",
                method="exact_match",
                tier=1,
                chunk_id=chunk_id,
                start_offset=exact_idx,
                end_offset=end_idx,
                matched_text=chunk_text[exact_idx:end_idx],
                similarity_score=100.0,
            )

        # -----------------------------------------------------------------
        # Tier 2: Whitespace collapse + full/half-width punctuation normalization
        # -----------------------------------------------------------------
        norm_chunk, orig_starts, orig_ends = normalize_with_offset_map(chunk_text)
        norm_quote, _, _ = normalize_with_offset_map(quote)

        if not norm_quote or not norm_chunk:
            return EvidenceVerification(
                status="unverified",
                method="not_found",
                tier=None,
                chunk_id=chunk_id,
            )

        norm_idx = norm_chunk.find(norm_quote)
        if norm_idx != -1:
            norm_end = norm_idx + len(norm_quote)
            orig_start = orig_starts[norm_idx]
            orig_end = orig_ends[norm_end - 1]
            return EvidenceVerification(
                status="verified",
                method="normalized_match",
                tier=2,
                chunk_id=chunk_id,
                start_offset=orig_start,
                end_offset=orig_end,
                matched_text=chunk_text[orig_start:orig_end],
                similarity_score=100.0,
            )

        # -----------------------------------------------------------------
        # Tier 3: Fuzzy Span Alignment (auxiliary only -> NEVER 'verified')
        # -----------------------------------------------------------------
        alignment = fuzz.partial_ratio_alignment(norm_quote, norm_chunk)
        if (
            alignment is not None
            and alignment.score >= self.fuzzy_threshold
            and alignment.dest_end > alignment.dest_start
        ):
            orig_start = orig_starts[alignment.dest_start]
            orig_end = orig_ends[alignment.dest_end - 1]
            return EvidenceVerification(
                status="needs_review",
                method="fuzzy_span_alignment",
                tier=3,
                chunk_id=chunk_id,
                start_offset=orig_start,
                end_offset=orig_end,
                matched_text=chunk_text[orig_start:orig_end],
                similarity_score=round(float(alignment.score), 2),
            )

        best_score = round(float(alignment.score), 2) if alignment is not None else 0.0
        return EvidenceVerification(
            status="unverified",
            method="not_found",
            tier=None,
            chunk_id=chunk_id,
            similarity_score=best_score,
        )

    def verify_extraction(
        self,
        chunks: Sequence[Mapping[str, Any]],
        llm_output: LLMJDExtractionOutput,
    ) -> VerifiedJDExtractionResult:
        """Deterministically verify all skills and hard requirements from an LLM output."""
        counts = {"verified": 0, "needs_review": 0, "unverified": 0}

        def _tally(ev: EvidenceVerification) -> EvidenceVerification:
            counts[ev.status] += 1
            return ev

        verified_skills: list[VerifiedSkillItem] = []
        for sk in llm_output.skills:
            ev = _tally(self.verify_quote(chunks, sk.source_chunk_id, sk.quote))
            verified_skills.append(
                VerifiedSkillItem(
                    skill_name=sk.skill_name,
                    requirement_type=sk.requirement_type,
                    source_chunk_id=sk.source_chunk_id,
                    quote=sk.quote,
                    evidence=ev,
                )
            )

        hr = llm_output.hard_requirements
        v_degree: VerifiedStringRequirement | None = None
        if hr.degree is not None:
            ev = _tally(self.verify_quote(chunks, hr.degree.source_chunk_id, hr.degree.quote))
            is_ok = ev.status == "verified"
            v_degree = VerifiedStringRequirement(
                raw_value=hr.degree.value,
                effective_value=hr.degree.value if is_ok else None,
                gate_status="verified" if is_ok else "unknown",
                gate_value=hr.degree.value if is_ok else "unknown",
                source_chunk_id=hr.degree.source_chunk_id,
                quote=hr.degree.quote,
                evidence=ev,
            )

        v_cohort: VerifiedStringRequirement | None = None
        if hr.graduation_cohort is not None:
            ev = _tally(
                self.verify_quote(
                    chunks,
                    hr.graduation_cohort.source_chunk_id,
                    hr.graduation_cohort.quote,
                )
            )
            is_ok = ev.status == "verified"
            v_cohort = VerifiedStringRequirement(
                raw_value=hr.graduation_cohort.value,
                effective_value=hr.graduation_cohort.value if is_ok else None,
                gate_status="verified" if is_ok else "unknown",
                gate_value=hr.graduation_cohort.value if is_ok else "unknown",
                source_chunk_id=hr.graduation_cohort.source_chunk_id,
                quote=hr.graduation_cohort.quote,
                evidence=ev,
            )

        v_months: VerifiedIntRequirement | None = None
        if hr.min_internship_months is not None:
            ev = _tally(
                self.verify_quote(
                    chunks,
                    hr.min_internship_months.source_chunk_id,
                    hr.min_internship_months.quote,
                )
            )
            is_ok = ev.status == "verified"
            v_months = VerifiedIntRequirement(
                raw_value=hr.min_internship_months.value,
                effective_value=hr.min_internship_months.value if is_ok else None,
                gate_status="verified" if is_ok else "unknown",
                gate_value=str(hr.min_internship_months.value) if is_ok else "unknown",
                source_chunk_id=hr.min_internship_months.source_chunk_id,
                quote=hr.min_internship_months.quote,
                evidence=ev,
            )

        return VerifiedJDExtractionResult(
            company_name=llm_output.company_name,
            city=llm_output.city,
            category=llm_output.category,
            recruitment_batch=llm_output.recruitment_batch,
            salary_raw=llm_output.salary_raw,
            skills=verified_skills,
            hard_requirements=VerifiedHardRequirements(
                degree=v_degree,
                graduation_cohort=v_cohort,
                min_internship_months=v_months,
            ),
            verified_count=counts["verified"],
            needs_review_count=counts["needs_review"],
            unverified_count=counts["unverified"],
        )
