"""Deterministic, immutable paragraph chunker for JD texts.

Produces stable `description_chunks = [{"chunk_id": "c1", "text": "..."}]`.
Once generated and persisted, chunk texts MUST be treated as immutable so
EvidenceVerifier character offsets `[start_offset, end_offset)` never drift.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from worker.pipelines.cleaner import clean_plain_text

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；.!?;])\s*")


@dataclass(frozen=True, slots=True)
class TextChunk:
    """Immutable text chunk anchored by deterministic sequential chunk_id."""

    chunk_id: str
    text: str

    def to_dict(self) -> dict[str, str]:
        return {"chunk_id": self.chunk_id, "text": self.text}


def _split_long_paragraph(paragraph: str, max_chars: int) -> list[str]:
    """Deterministically split an overly long paragraph on sentence boundaries."""
    if len(paragraph) <= max_chars:
        return [paragraph]

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(paragraph) if s.strip()]
    if len(sentences) <= 1:
        # Hard fallback only when a single sentence exceeds max_chars
        return [
            paragraph[i : i + max_chars].strip()
            for i in range(0, len(paragraph), max_chars)
            if paragraph[i : i + max_chars].strip()
        ]

    segments: list[str] = []
    current = ""
    for sent in sentences:
        if not current:
            current = sent
        elif len(current) + 1 + len(sent) <= max_chars:
            sep = "" if (not current[-1].isascii() and not sent[0].isascii()) else " "
            current = f"{current}{sep}{sent}"
        else:
            segments.append(current)
            current = sent
    if current:
        segments.append(current)
    return segments


def build_description_chunks(
    cleaned_text: str,
    *,
    max_chunk_chars: int = 600,
) -> tuple[TextChunk, ...]:
    """Split cleaned text into deterministic, immutable TextChunk tuples."""
    normalized = clean_plain_text(cleaned_text)
    if not normalized:
        return ()

    raw_paragraphs = [line.strip() for line in normalized.split("\n") if line.strip()]
    pieces: list[str] = []
    for para in raw_paragraphs:
        pieces.extend(_split_long_paragraph(para, max_chars=max_chunk_chars))

    return tuple(
        TextChunk(chunk_id=f"c{idx}", text=piece)
        for idx, piece in enumerate(pieces, start=1)
    )


def chunks_to_dicts(chunks: tuple[TextChunk, ...] | list[TextChunk]) -> list[dict[str, str]]:
    """Serialize immutable chunks into JSONB-compatible dict list."""
    return [c.to_dict() for c in chunks]
