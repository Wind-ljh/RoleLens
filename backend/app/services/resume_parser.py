"""Privacy-isolated PDF (PyMuPDF/fitz) and DOCX (python-docx) resume parser.

Privacy & Safety Red Lines:
- Raw resume text, candidate names, phone numbers, emails, and chunk contents
  MUST NEVER be written to standard application logs.
- Enforces file extension, magic-byte header, and maximum file size checks.
- Provides an atomic deletion helper that cleans up both DB rows and local file artifacts.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import fitz  # PyMuPDF
from docx import Document
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.resume import Resume
from worker.pipelines.cleaner import clean_plain_text

logger = logging.getLogger("jobpilot.resume_parser")

ResumeSectionType = Literal["summary", "education", "skills", "projects", "internships"]

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx"})
PDF_MAGIC = b"%PDF-"
DOCX_MAGIC = b"PK\x03\x04"
DEFAULT_MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB

SECTION_HEADING_PATTERNS: tuple[tuple[ResumeSectionType, re.Pattern[str]], ...] = (
    (
        "education",
        re.compile(
            r"^(?:[\d一二三四五六七八九十]+[、.．\s]*)?"
            r"(?:教育背景|教育经历|学历背景|学习经历|education|academic\s+background)\s*[:：]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "skills",
        re.compile(
            r"^(?:[\d一二三四五六七八九十]+[、.．\s]*)?"
            r"(?:专业技能|技术栈|个人技能|技能特长|核心技能|skills|technical\s+skills)\s*[:：]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "internships",
        re.compile(
            r"^(?:[\d一二三四五六七八九十]+[、.．\s]*)?"
            r"(?:实习经历|工作经历|实习与工作经历|工作/实习经历|internships?|work\s+experience|experience)\s*[:：]?$",
            re.IGNORECASE,
        ),
    ),
    (
        "projects",
        re.compile(
            r"^(?:[\d一二三四五六七八九十]+[、.．\s]*)?"
            r"(?:项目经历|项目经验|科研与项目经历|代表项目|projects?|project\s+experience)\s*[:：]?$",
            re.IGNORECASE,
        ),
    ),
)


class ResumeValidationError(ValueError):
    """Raised when an uploaded resume violates extension, magic-byte, or size limits."""


@dataclass(frozen=True, slots=True)
class ResumeChunk:
    chunk_id: str
    section: ResumeSectionType
    text: str

    def to_dict(self) -> dict[str, str]:
        return {
            "chunk_id": self.chunk_id,
            "section": self.section,
            "text": self.text,
        }


@dataclass(frozen=True, slots=True)
class ParsedResumeResult:
    file_type: Literal["pdf", "docx"]
    file_hash: str
    size_bytes: int
    resume_chunks: tuple[ResumeChunk, ...]
    sections: dict[ResumeSectionType, list[str]] = field(default_factory=dict)

    def chunks_as_dicts(self) -> list[dict[str, str]]:
        return [c.to_dict() for c in self.resume_chunks]


def validate_resume_bytes(
    *,
    file_name: str,
    file_bytes: bytes,
    max_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> Literal["pdf", "docx"]:
    """Validate extension, non-empty size limit, and binary magic bytes."""
    ext = Path(file_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ResumeValidationError(
            f"Unsupported resume file extension '{ext}'. Allowed: {sorted(ALLOWED_EXTENSIONS)}"
        )

    size = len(file_bytes)
    if size == 0:
        raise ResumeValidationError("Resume file is empty.")
    if size > max_size_bytes:
        raise ResumeValidationError(
            f"Resume file exceeds max size limit ({size} > {max_size_bytes} bytes)."
        )

    if ext == ".pdf":
        if not file_bytes.startswith(PDF_MAGIC):
            raise ResumeValidationError("Invalid PDF header signature (magic bytes mismatch).")
        return "pdf"

    if not file_bytes.startswith(DOCX_MAGIC):
        raise ResumeValidationError("Invalid DOCX/ZIP header signature (magic bytes mismatch).")
    return "docx"


def _extract_pdf_text(file_bytes: bytes) -> str:
    pages: list[str] = []
    with fitz.open(stream=file_bytes, filetype="pdf") as doc:
        for page in doc:
            page_text = page.get_text("text")
            if page_text:
                pages.append(page_text)
    return clean_plain_text("\n".join(pages))


def _extract_docx_text(file_bytes: bytes) -> str:
    doc = Document(io.BytesIO(file_bytes))
    lines: list[str] = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            lines.append(text)
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return clean_plain_text("\n".join(lines))


def _detect_section_heading(line: str) -> ResumeSectionType | None:
    stripped = line.strip().strip("#*=-—·• ")
    if not stripped or len(stripped) > 40:
        return None
    for sec_type, pattern in SECTION_HEADING_PATTERNS:
        if pattern.match(stripped):
            return sec_type
    return None


def _segment_resume_text(
    cleaned_text: str,
) -> tuple[tuple[ResumeChunk, ...], dict[ResumeSectionType, list[str]]]:
    sections: dict[ResumeSectionType, list[str]] = {
        "summary": [],
        "education": [],
        "skills": [],
        "projects": [],
        "internships": [],
    }

    current_section: ResumeSectionType = "summary"
    chunks: list[ResumeChunk] = []

    for raw_line in cleaned_text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        heading_sec = _detect_section_heading(line)
        if heading_sec is not None:
            current_section = heading_sec
            continue

        sections[current_section].append(line)
        chunks.append(
            ResumeChunk(
                chunk_id=f"r{len(chunks) + 1}",
                section=current_section,
                text=line,
            )
        )

    return tuple(chunks), sections


def parse_resume_bytes(
    *,
    file_name: str,
    file_bytes: bytes,
    max_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> ParsedResumeResult:
    """Parse PDF or DOCX resume bytes into structured chunks without logging PII."""
    file_type = validate_resume_bytes(
        file_name=file_name,
        file_bytes=file_bytes,
        max_size_bytes=max_size_bytes,
    )
    file_hash = hashlib.sha256(file_bytes).hexdigest()

    if file_type == "pdf":
        cleaned_text = _extract_pdf_text(file_bytes)
    else:
        cleaned_text = _extract_docx_text(file_bytes)

    chunks, sections = _segment_resume_text(cleaned_text)

    # Privacy-scrubbed metadata-only log: NEVER log raw text, filename PII, or chunk content
    section_counts = {k: len(v) for k, v in sections.items() if v}
    logger.info(
        "Parsed resume artifact file_type=%s file_hash=%s size_bytes=%d chunks=%d sections=%s",
        file_type,
        file_hash[:12],
        len(file_bytes),
        len(chunks),
        section_counts,
    )

    return ParsedResumeResult(
        file_type=file_type,
        file_hash=file_hash,
        size_bytes=len(file_bytes),
        resume_chunks=chunks,
        sections=sections,
    )


def parse_resume_file(
    file_path: Path | str,
    *,
    max_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> ParsedResumeResult:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Resume file not found: {path.name}")
    return parse_resume_bytes(
        file_name=path.name,
        file_bytes=path.read_bytes(),
        max_size_bytes=max_size_bytes,
    )


async def atomic_delete_resume(
    *,
    resume_id: uuid.UUID,
    db_session: AsyncSession | None = None,
    stored_file_path: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically clean up database record (cascading embeddings) and stored local file.

    Database deletion is committed first inside a transaction; if DB deletion fails,
    the file is left untouched so state stays consistent. If file removal fails after DB
    commit, the exception is surfaced without leaking PII.
    """
    db_deleted = False
    file_deleted = False

    if db_session is not None:
        res = await db_session.execute(delete(Resume).where(Resume.id == resume_id))
        await db_session.commit()
        db_deleted = (res.rowcount or 0) > 0

    if stored_file_path is not None:
        path = Path(stored_file_path)
        if path.exists():
            path.unlink()
            file_deleted = True

    logger.info(
        "Atomic resume cleanup completed resume_id=%s db_deleted=%s file_deleted=%s",
        str(resume_id),
        db_deleted,
        file_deleted,
    )
    return {
        "resume_id": str(resume_id),
        "db_deleted": db_deleted,
        "file_deleted": file_deleted,
    }
