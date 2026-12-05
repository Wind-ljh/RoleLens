"""Tests for PDF/DOCX resume parser, validation, privacy log scrubbing, and atomic cleanup."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import fitz
import pytest
from docx import Document

from backend.app.services.resume_parser import (
    ResumeValidationError,
    atomic_delete_resume,
    parse_resume_bytes,
    parse_resume_file,
)

SENSITIVE_NAME = "张三丰测试隐私名"
SENSITIVE_PHONE = "13800138999"
SENSITIVE_EMAIL = "private_candidate_999@swu.edu.cn"


def _build_sample_docx(path: Path) -> Path:
    doc = Document()
    doc.add_paragraph(f"{SENSITIVE_NAME} | {SENSITIVE_PHONE} | {SENSITIVE_EMAIL}")
    doc.add_paragraph("教育背景")
    doc.add_paragraph("西南大学 计算机科学与技术 本科 2027届")
    doc.add_paragraph("专业技能")
    doc.add_paragraph("Python, FastAPI, PostgreSQL, C++, LangGraph")
    doc.add_paragraph("项目经历")
    doc.add_paragraph("JobPilot 高校就业推荐系统：实现 bm25s 与 pgvector 混合检索")
    doc.add_paragraph("实习经历")
    doc.add_paragraph("某互联网公司 后端研发实习生（2026.06 - 2026.09）")
    doc.save(str(path))
    return path


def _build_sample_pdf(path: Path) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    lines = [
        f"Candidate: {SENSITIVE_EMAIL} Phone: {SENSITIVE_PHONE}",
        "Education",
        "Southwest University B.S. Computer Science 2027",
        "Skills",
        "Python, C++, Node.js, BGE-M3, LangGraph",
        "Projects",
        "JobPilot Hybrid Retrieval Engine with pgvector",
        "Internships",
        "Backend Engineering Intern at Cloud Corp",
    ]
    y = 60
    for line in lines:
        page.insert_text((50, y), line, fontsize=11)
        y += 22
    doc.save(str(path))
    doc.close()
    return path


def test_docx_resume_parsing_and_log_privacy_scrubbing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    docx_path = _build_sample_docx(tmp_path / f"{SENSITIVE_NAME}_resume.docx")

    with caplog.at_level(logging.DEBUG, logger="jobpilot.resume_parser"):
        parsed = parse_resume_file(docx_path)

    assert parsed.file_type == "docx"
    assert len(parsed.resume_chunks) >= 5
    assert parsed.sections["education"]
    assert parsed.sections["skills"]
    assert parsed.sections["projects"]
    assert parsed.sections["internships"]

    # Privacy Red Line: NO resume content or PII may appear in application logs
    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert parsed.file_hash[:12] in all_logs
    for pii in (SENSITIVE_NAME, SENSITIVE_PHONE, SENSITIVE_EMAIL, "西南大学", "JobPilot"):
        assert pii not in all_logs


def test_pdf_resume_parsing_and_log_privacy_scrubbing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pdf_path = _build_sample_pdf(tmp_path / "candidate_cv.pdf")

    with caplog.at_level(logging.DEBUG, logger="jobpilot.resume_parser"):
        parsed = parse_resume_file(pdf_path)

    assert parsed.file_type == "pdf"
    assert any("Southwest University" in line for line in parsed.sections["education"])
    assert any("BGE-M3" in line for line in parsed.sections["skills"])
    assert any("JobPilot" in line for line in parsed.sections["projects"])
    assert any("Backend Engineering Intern" in line for line in parsed.sections["internships"])

    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    for pii in (SENSITIVE_PHONE, SENSITIVE_EMAIL, "Southwest University"):
        assert pii not in all_logs


def test_resume_file_validation_errors() -> None:
    with pytest.raises(ResumeValidationError, match="extension"):
        parse_resume_bytes(file_name="malware.exe", file_bytes=b"MZ...")

    with pytest.raises(ResumeValidationError, match="PDF header"):
        parse_resume_bytes(file_name="spoofed.pdf", file_bytes=b"not a real pdf")

    with pytest.raises(ResumeValidationError, match="DOCX/ZIP header"):
        parse_resume_bytes(file_name="spoofed.docx", file_bytes=b"not a zip")

    with pytest.raises(ResumeValidationError, match="max size"):
        parse_resume_bytes(
            file_name="huge.pdf",
            file_bytes=b"%PDF-" + b"0" * 200,
            max_size_bytes=50,
        )


@pytest.mark.asyncio
async def test_atomic_delete_resume_removes_db_and_file(tmp_path: Path) -> None:
    stored = tmp_path / "resume_copy.pdf"
    stored.write_bytes(b"%PDF-1.4 dummy")
    assert stored.exists()

    mock_session = AsyncMock()
    exec_result = MagicMock()
    exec_result.rowcount = 1
    mock_session.execute.return_value = exec_result

    rid = uuid.uuid4()
    outcome = await atomic_delete_resume(
        resume_id=rid,
        db_session=mock_session,
        stored_file_path=stored,
    )

    assert outcome["db_deleted"] is True
    assert outcome["file_deleted"] is True
    assert not stored.exists()
    mock_session.execute.assert_awaited_once()
    mock_session.commit.assert_awaited_once()
