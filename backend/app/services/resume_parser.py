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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import fitz  # PyMuPDF
from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.resume import Resume
from worker.pipelines.cleaner import clean_plain_text

logger = logging.getLogger("jobpilot.resume_parser")

ResumeSectionType = Literal[
    "header",
    "summary",
    "education",
    "skills",
    "projects",
    "internships",
    "awards",
    "campus",
    "other",
]

ALL_RESUME_SECTIONS: tuple[ResumeSectionType, ...] = (
    "header",
    "summary",
    "education",
    "skills",
    "projects",
    "internships",
    "awards",
    "campus",
    "other",
)

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx"})
PDF_MAGIC = b"%PDF-"
DOCX_MAGIC = b"PK\x03\x04"
DEFAULT_MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB

_HEADING_DECOR_STRIP = "#*=-—_~|丨▎▍▌█◆◇●○▪▫▸▶★☆✦✧·•/\\【】[]()（）<>《》「」 \t"
_HEADING_PREFIX_RE = re.compile(
    r"^(?:(?:part|section)\s*\d+|[0-9]{1,2}|[一二三四五六七八九十]+)\s*[、.．:：)\]）\-—/\s]+\s*",
    re.IGNORECASE,
)

_SECTION_HEADING_CORE: tuple[tuple[ResumeSectionType, str], ...] = (
    (
        "education",
        r"(?:教育背景|教育经历|学历背景|学习经历|学业背景|求学经历|education|academic\s+background)",
    ),
    (
        "skills",
        r"(?:专业技能|证书与技能|技能与证书|技能特长|个人技能|技术栈|核心技能|编程技能|IT\s*技能|计算机技能|语言与技能|技能水平|技术能力|skills?(?:\s*(?:&|and|/)\s*certificates?)?|technical\s+skills)",
    ),
    (
        "internships",
        r"(?:实习经历|工作经历|实习与工作(?:经历)?|工作[/与及]实习(?:经历)?|实践与实习|教学经历|教研经历|临床实习|律所实习|审计实习|实践经历|实习经验|工作经验|职业经历|internships?|work\s+experience|professional\s+experience|employment|experience)",
    ),
    (
        "projects",
        r"(?:项目经历|项目经验|核心项目|科研与项目(?:经历)?|项目与科研|代表项目|研发项目|课题经历|学术项目|作品集|设计作品|调研报告|案例分析|projects?|project\s+experience|research\s*(?:&|and)?\s*projects?|portfolio)",
    ),
    (
        "awards",
        r"(?:荣誉奖项|获奖情况|竞赛获奖|奖项与荣誉|荣誉与奖项|所获奖项|获奖经历|奖学金(?:与荣誉)?|竞赛经历|awards?|honors?(?:\s*(?:&|and)\s*awards?)?)",
    ),
    (
        "campus",
        r"(?:校园实践|校园经历|学生工作|社团经历|社会实践|在校实践|组织经历|校园活动|学生干部(?:经历)?|campus(?:\s+experience|\s+activities)?|extracurricular(?:s|\s+activities)?|leadership)",
    ),
    (
        "other",
        r"(?:自我评价|个人总结|个人优势|综合评价|英语与证书|资格证书|执业资格|专业证书|证书情况|语言能力|论文发表|学术成果|科研成果|专利与论文|其他补充|其他信息|兴趣爱好|self[\s\-]*assessment|personal\s+summary|summary|publications?|certificates?)",
    ),
)

# Standalone heading pattern (allows optional trailing English subtitle like `教育背景 Education` or `证书与技能 / SKILLS`)
SECTION_HEADING_PATTERNS: tuple[tuple[ResumeSectionType, re.Pattern[str]], ...] = tuple(
    (
        sec,
        re.compile(
            rf"^{core}(?:\s*[/|｜\-—]?\s*[A-Za-z][A-Za-z\s&/\-]{{1,28}})?\s*[:：]?$",
            re.IGNORECASE,
        ),
    )
    for sec, core in _SECTION_HEADING_CORE
)

# Inline heading + colon + content on the same line (e.g. `专业技能：熟悉 Python、FastAPI`)
_INLINE_HEADING_PATTERNS: tuple[tuple[ResumeSectionType, re.Pattern[str]], ...] = tuple(
    (
        sec,
        re.compile(
            rf"^{core}\s*[:：]\s*(?P<rest>\S.+)$",
            re.IGNORECASE,
        ),
    )
    for sec, core in _SECTION_HEADING_CORE
)

_PERSONAL_HEADER_LINE_RE = re.compile(
    r"(?:^(?:姓\s*名|求职意向|意向岗位|目标岗位|期望岗位|联系电话|手机号码?|电子邮箱|个人主页|政治面貌|出生年月|籍\s*贯|现居地?)\s*[:：])"
    r"|(?:1[3-9]\d[\s\-]?\d{4}[\s\-]?\d{4}.*[@|｜])"
    r"|(?:[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})"
    r"|(?:(?:github\.com|gitee\.com|linkedin\.com|behance\.net|dribbble\.com|zcool\.com\.cn)/[A-Za-z0-9_.\-]+)",
    re.IGNORECASE,
)

_SECTION_DISPLAY_TITLES: dict[str, str] = {
    "education": "教育背景",
    "skills": "专业技能",
    "projects": "项目经历",
    "internships": "实习经历",
    "awards": "荣誉奖项",
    "campus": "校园实践",
    "other": "其他补充",
}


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
    # Iterate paragraphs and tables in true XML document order so section headers stay aligned
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            text = Paragraph(child, doc).text.strip()
            if text:
                lines.append(text)
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            for row in tbl.rows:
                dedup_cells: list[str] = []
                for cell in row.cells:
                    c_text = " ".join(
                        ln.strip() for ln in cell.text.splitlines() if ln.strip()
                    )
                    if c_text and (not dedup_cells or dedup_cells[-1] != c_text):
                        dedup_cells.append(c_text)
                if dedup_cells:
                    lines.append(" | ".join(dedup_cells))
    return clean_plain_text("\n".join(lines))


def _normalize_heading_candidate(line: str) -> str:
    stripped = line.strip().strip(_HEADING_DECOR_STRIP)
    stripped = _HEADING_PREFIX_RE.sub("", stripped).strip().strip(_HEADING_DECOR_STRIP)
    return stripped


def _detect_section_heading(line: str) -> ResumeSectionType | None:
    stripped = _normalize_heading_candidate(line)
    if not stripped or len(stripped) > 44:
        return None
    for sec_type, pattern in SECTION_HEADING_PATTERNS:
        if pattern.match(stripped):
            return sec_type
    return None


def _detect_inline_section_heading(line: str) -> tuple[ResumeSectionType, str] | None:
    stripped = _normalize_heading_candidate(line)
    if not stripped or len(stripped) > 220:
        return None
    for sec_type, pattern in _INLINE_HEADING_PATTERNS:
        m = pattern.match(stripped)
        if m:
            rest = m.group("rest").strip()
            if rest:
                return sec_type, rest
    return None


def _is_personal_header_line(line: str, *, seen_formal_section: bool) -> bool:
    if not seen_formal_section:
        return True
    # Catch stray contact/intention header lines (e.g., from floating header boxes) if short
    if len(line) <= 95 and _PERSONAL_HEADER_LINE_RE.search(line):
        # Do not misclassify project descriptions that mention GitHub repo links alongside tech verbs
        if any(
            kw in line
            for kw in ("实现", "负责", "设计", "开发", "搭建", "优化", "基于", "采用")
        ):
            return False
        return True
    return False


def _segment_resume_text(
    cleaned_text: str,
) -> tuple[tuple[ResumeChunk, ...], dict[ResumeSectionType, list[str]]]:
    sections: dict[ResumeSectionType, list[str]] = {
        sec: [] for sec in ALL_RESUME_SECTIONS
    }

    current_section: ResumeSectionType = "header"
    seen_formal_section = False
    chunks: list[ResumeChunk] = []

    for raw_line in cleaned_text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue

        heading_sec = _detect_section_heading(line)
        if heading_sec is not None:
            current_section = heading_sec
            seen_formal_section = True
            continue

        inline_match = _detect_inline_section_heading(line)
        if inline_match is not None:
            current_section, inline_rest = inline_match
            seen_formal_section = True
            sections[current_section].append(inline_rest)
            chunks.append(
                ResumeChunk(
                    chunk_id=f"r{len(chunks) + 1}",
                    section=current_section,
                    text=inline_rest,
                )
            )
            continue

        target_sec: ResumeSectionType = (
            "header"
            if _is_personal_header_line(line, seen_formal_section=seen_formal_section)
            else current_section
        )
        sections[target_sec].append(line)
        chunks.append(
            ResumeChunk(
                chunk_id=f"r{len(chunks) + 1}",
                section=target_sec,
                text=line,
            )
        )

    return tuple(chunks), sections


def resegment_resume_chunks(
    existing_chunks: Sequence[Mapping[str, Any]],
) -> tuple[tuple[ResumeChunk, ...], dict[ResumeSectionType, list[str]]]:
    """Re-run section segmentation over existing stored chunks (for one-click re-parse)."""
    reconstructed_lines: list[str] = []
    last_formal_sec: str | None = None

    for ch in existing_chunks:
        sec = str(ch.get("section") or "").strip()
        txt = str(ch.get("text") or "").strip()
        if not txt:
            continue
        # Preserve already-established formal section boundaries while allowing embedded
        # sub-headings (like `荣誉奖项`, `证书与技能`, `校园实践` previously stuck inside `projects`)
        # to split cleanly into their own sections!
        if (
            sec in _SECTION_DISPLAY_TITLES
            and sec != last_formal_sec
            and _detect_section_heading(txt) is None
            and _detect_inline_section_heading(txt) is None
            and not _is_personal_header_line(txt, seen_formal_section=False
                if (last_formal_sec is None and _PERSONAL_HEADER_LINE_RE.search(txt))
                else True
            )
        ):
            reconstructed_lines.append(_SECTION_DISPLAY_TITLES[sec])
            last_formal_sec = sec
        elif sec in ("header", "summary"):
            last_formal_sec = None
        reconstructed_lines.append(txt)

    return _segment_resume_text(clean_plain_text("\n".join(reconstructed_lines)))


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


def parse_resume_plain_text(
    text: str,
    *,
    file_name: str = "pasted_resume.txt",
) -> ParsedResumeResult:
    """Parse pasted plain-text resume content into structured chunks without logging PII."""
    del file_name
    cleaned_text = clean_plain_text(text or "")
    if len(cleaned_text.strip()) < 20:
        raise ResumeValidationError("粘贴的简历文本过短，请至少输入 20 个有效字符。")
    raw_bytes = cleaned_text.encode("utf-8")
    file_hash = hashlib.sha256(raw_bytes).hexdigest()
    chunks, sections = _segment_resume_text(cleaned_text)
    if not chunks:
        raise ResumeValidationError("未能从文本中识别出有效简历内容，请检查后重试。")
    section_counts = {k: len(v) for k, v in sections.items() if v}
    logger.info(
        "Parsed pasted resume text file_hash=%s size_bytes=%d chunks=%d sections=%s",
        file_hash[:12],
        len(raw_bytes),
        len(chunks),
        section_counts,
    )
    return ParsedResumeResult(
        file_type="txt",
        file_hash=file_hash,
        size_bytes=len(raw_bytes),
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
