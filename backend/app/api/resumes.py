"""Resume upload, inspection, manual review patching, and atomic deletion routes."""

from __future__ import annotations

import asyncio
import time
import uuid
from functools import partial
from pathlib import Path
from typing import Any

from anyio import CapacityLimiter, to_process
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import get_current_user
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.user import UserProfile
from backend.app.schemas.resume_profile import (
    ResumeChunkItem,
    ResumeDeleteResponse,
    ResumeDetailResponse,
    ResumeListResponse,
    ResumePatchRequest,
    ResumeSummary,
    ResumeTextUploadRequest,
)
from backend.app.services.analytics_service import record_ai_usage_safe
from backend.app.services.pii_sanitizer import (
    build_outbound_resume_text,
    extract_resume_skills,
    sanitize_pii_text,
    sanitize_resume_chunks,
)
from backend.app.services.resume_parser import (
    DEFAULT_MAX_FILE_SIZE_BYTES,
    ResumeValidationError,
    atomic_delete_resume,
    parse_resume_bytes,
    parse_resume_plain_text,
    resegment_resume_chunks,
)
from backend.app.services.retriever import EmbeddingProvider, embed_single_text

router = APIRouter(prefix="/api/resumes", tags=["resumes"])
# PyMuPDF is not thread-safe; bound the number of parser processes on small hosts.
_parse_limiter = CapacityLimiter(1)


def get_resume_embedding_provider(
    settings: Settings = Depends(get_settings),
) -> EmbeddingProvider | None:
    """Optional EmbeddingProvider dependency (returns None when offline/unconfigured)."""
    if (
        not settings.embedding_api_key
        or settings.embedding_api_key == "your_api_key_here"
        or settings.embedding_api_key == "your_siliconflow_api_key_here"
    ):
        return None
    from backend.app.services.embedding_client import (
        UnifiedEmbeddingClient,
        build_model_spec,
    )

    spec = build_model_spec(settings.embedding_model)
    return UnifiedEmbeddingClient.from_spec(
        spec,
        api_key=settings.embedding_api_key,
        base_url=settings.embedding_base_url,
        timeout_seconds=12.0,
        max_retries=1,
    )


def _build_parsed_profile(
    sanitized_chunks: list[dict[str, str]],
) -> dict[str, Any]:
    sections: dict[str, list[str]] = {
        "education": [],
        "skills": [],
        "projects": [],
        "internships": [],
        "awards": [],
        "campus": [],
        "other": [],
    }
    for ch in sanitized_chunks:
        sec = ch.get("section", "summary")
        if sec in sections:
            sections[sec].append(ch["text"])

    # Prioritize core skill extraction from skills + projects + internships, then full outbound text
    priority_text = "\n".join(
        sections["skills"] + sections["projects"] + sections["internships"]
    )
    outbound_text = build_outbound_resume_text(sanitized_chunks)
    combined_scan = f"{priority_text}\n{outbound_text}".strip()
    extracted_skills = extract_resume_skills(combined_scan)
    return {
        "sections": sections,
        "extracted_skills": extracted_skills,
        "pii_sanitized": True,
    }


def _sanitize_profile_dict(profile: dict[str, Any] | None) -> dict[str, Any] | None:
    if profile is None:
        return None
    cleaned: dict[str, Any] = {}
    for k, v in profile.items():
        if isinstance(v, str):
            cleaned[k] = sanitize_pii_text(v)
        elif isinstance(v, list):
            cleaned[k] = [
                sanitize_pii_text(item) if isinstance(item, str) else item
                for item in v
            ]
        elif isinstance(v, dict):
            cleaned[k] = _sanitize_profile_dict(v)
        else:
            cleaned[k] = v
    return cleaned


def _resolve_version_label(file_name: str, explicit_label: str | None) -> str:
    if explicit_label and explicit_label.strip():
        return explicit_label.strip()[:120]
    stem = Path(file_name).stem.strip()
    return stem[:120] if stem else "未命名简历"


def _to_resume_detail(resume: Resume, *, vectorized: bool) -> ResumeDetailResponse:
    return ResumeDetailResponse(
        id=resume.id,
        file_name=resume.file_name,
        file_type=resume.file_type,
        file_hash=resume.file_hash,
        major=resume.major,
        graduation_cohort=resume.graduation_cohort,
        version_label=resume.version_label,
        is_active=bool(resume.is_active),
        resume_chunks=[ResumeChunkItem(**c) for c in (resume.resume_chunks or [])],
        parsed_profile=resume.parsed_profile,
        vectorized=vectorized,
        created_at=resume.created_at,
    )


@router.get("", response_model=ResumeListResponse)
async def list_resumes(
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ResumeListResponse:
    rows = (
        await db.execute(
            select(Resume)
            .where(Resume.user_id == user.id)
            .order_by(Resume.is_active.desc(), Resume.created_at.desc())
        )
    ).scalars().all()
    items = [
        ResumeSummary(
            id=r.id,
            file_name=r.file_name,
            version_label=r.version_label,
            is_active=bool(r.is_active),
            skills_count=len((r.parsed_profile or {}).get("extracted_skills") or []),
            created_at=r.created_at,
        )
        for r in rows
    ]
    return ResumeListResponse(total=len(items), items=items)


@router.post("/upload", response_model=ResumeDetailResponse)
async def upload_resume(
    file: UploadFile = File(...),
    major: str | None = Form(default=None),
    graduation_cohort: str | None = Form(default=None),
    version_label: str | None = Form(default=None),
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    embedding_provider: EmbeddingProvider | None = Depends(
        get_resume_embedding_provider
    ),
    settings: Settings = Depends(get_settings),
) -> ResumeDetailResponse:
    t0 = time.perf_counter()
    file_name = file.filename or "resume.pdf"
    file_bytes = await file.read(DEFAULT_MAX_FILE_SIZE_BYTES + 1)

    try:
        parsed = await to_process.run_sync(
            partial(parse_resume_bytes, file_name=file_name, file_bytes=file_bytes),
            limiter=_parse_limiter,
        )
    except ResumeValidationError as exc:
        await record_ai_usage_safe(
            db,
            user_id=user.user_id or user.id,
            feature="resume_parse",
            status="error",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            action_detail="upload",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    sanitized_chunks = sanitize_resume_chunks(parsed.chunks_as_dicts())
    parsed_profile = _build_parsed_profile(sanitized_chunks)

    await db.execute(
        update(Resume).where(Resume.user_id == user.id).values(is_active=False)
    )

    resume = Resume(
        user_id=user.id,
        file_name=file_name,
        file_type=parsed.file_type,
        file_hash=parsed.file_hash,
        major=major.strip() if major else None,
        graduation_cohort=graduation_cohort.strip() if graduation_cohort else None,
        version_label=_resolve_version_label(file_name, version_label),
        is_active=True,
        resume_chunks=sanitized_chunks,
        parsed_profile=parsed_profile,
    )
    db.add(resume)
    await db.flush()

    vectorized = False
    if embedding_provider is not None:
        outbound_text = build_outbound_resume_text(sanitized_chunks)
        if outbound_text:
            vec = await embed_single_text(embedding_provider, outbound_text, as_query=True)
            db.add(
                ResumeEmbedding(
                    resume_id=resume.id,
                    chunk_id="outbound_summary",
                    section_type="outbound",
                    model_name=getattr(
                        embedding_provider, "model", settings.embedding_model
                    ),
                    embedding=vec,
                )
            )
            vectorized = True

    await db.commit()
    await record_ai_usage_safe(
        db,
        user_id=user.user_id or user.id,
        feature="resume_parse",
        status="success",
        latency_ms=int((time.perf_counter() - t0) * 1000),
        action_detail="upload",
    )
    return _to_resume_detail(resume, vectorized=vectorized)


@router.post("/upload-text", response_model=ResumeDetailResponse)
async def upload_resume_text(
    req: ResumeTextUploadRequest,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    embedding_provider: EmbeddingProvider | None = Depends(
        get_resume_embedding_provider
    ),
    settings: Settings = Depends(get_settings),
) -> ResumeDetailResponse:
    """Create and activate a sanitized resume version from pasted plain text (mobile-friendly)."""
    t0 = time.perf_counter()
    try:
        parsed = await asyncio.to_thread(parse_resume_plain_text, req.text)
    except ResumeValidationError as exc:
        await record_ai_usage_safe(
            db,
            user_id=user.user_id or user.id,
            feature="resume_parse",
            status="error",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            action_detail="text_paste",
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    sanitized_chunks = sanitize_resume_chunks(parsed.chunks_as_dicts())
    parsed_profile = _build_parsed_profile(sanitized_chunks)

    await db.execute(
        update(Resume).where(Resume.user_id == user.id).values(is_active=False)
    )

    label = _resolve_version_label("粘贴文本简历", req.version_label)
    resume = Resume(
        user_id=user.id,
        file_name=f"{label}.txt",
        file_type="txt",
        file_hash=parsed.file_hash,
        major=req.major.strip() if req.major else None,
        graduation_cohort=req.graduation_cohort.strip() if req.graduation_cohort else None,
        version_label=label,
        is_active=True,
        resume_chunks=sanitized_chunks,
        parsed_profile=parsed_profile,
    )
    db.add(resume)
    await db.flush()

    vectorized = False
    if embedding_provider is not None:
        outbound_text = build_outbound_resume_text(sanitized_chunks)
        if outbound_text:
            vec = await embed_single_text(embedding_provider, outbound_text, as_query=True)
            db.add(
                ResumeEmbedding(
                    resume_id=resume.id,
                    chunk_id="outbound_summary",
                    section_type="outbound",
                    model_name=getattr(
                        embedding_provider, "model", settings.embedding_model
                    ),
                    embedding=vec,
                )
            )
            vectorized = True

    await db.commit()
    await record_ai_usage_safe(
        db,
        user_id=user.user_id or user.id,
        feature="resume_parse",
        status="success",
        latency_ms=int((time.perf_counter() - t0) * 1000),
        action_detail="text_paste",
    )
    return _to_resume_detail(resume, vectorized=vectorized)


@router.post("/{resume_id}/activate", response_model=ResumeDetailResponse)
async def activate_resume(
    resume_id: uuid.UUID,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ResumeDetailResponse:
    resume = (
        await db.execute(
            select(Resume).where(Resume.id == resume_id, Resume.user_id == user.id)
        )
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(status_code=404, detail=f"Resume {resume_id} not found")

    await db.execute(
        update(Resume).where(Resume.user_id == user.id).values(is_active=False)
    )
    resume.is_active = True
    await db.commit()

    emb_exists = (
        await db.execute(
            select(ResumeEmbedding.id).where(ResumeEmbedding.resume_id == resume_id)
        )
    ).first()
    return _to_resume_detail(resume, vectorized=(emb_exists is not None))


@router.get("/{resume_id}", response_model=ResumeDetailResponse)
async def get_resume_detail(
    resume_id: uuid.UUID,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ResumeDetailResponse:
    resume = (
        await db.execute(
            select(Resume).where(Resume.id == resume_id, Resume.user_id == user.id)
        )
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(status_code=404, detail=f"Resume {resume_id} not found")

    emb_exists = (
        await db.execute(
            select(ResumeEmbedding.id).where(ResumeEmbedding.resume_id == resume_id)
        )
    ).first()
    return _to_resume_detail(resume, vectorized=(emb_exists is not None))


@router.patch("/{resume_id}", response_model=ResumeDetailResponse)
async def patch_resume(
    resume_id: uuid.UUID,
    patch: ResumePatchRequest,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    embedding_provider: EmbeddingProvider | None = Depends(
        get_resume_embedding_provider
    ),
    settings: Settings = Depends(get_settings),
) -> ResumeDetailResponse:
    resume = (
        await db.execute(
            select(Resume).where(Resume.id == resume_id, Resume.user_id == user.id)
        )
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(status_code=404, detail=f"Resume {resume_id} not found")

    fields = patch.model_fields_set
    if "major" in fields:
        resume.major = patch.major
    if "graduation_cohort" in fields:
        resume.graduation_cohort = patch.graduation_cohort
    if "version_label" in fields:
        resume.version_label = (
            patch.version_label.strip()[:120]
            if (patch.version_label and patch.version_label.strip())
            else None
        )
    chunks_changed = "resume_chunks" in fields and patch.resume_chunks is not None
    profile_changed = "parsed_profile" in fields
    if chunks_changed and patch.resume_chunks is not None:
        sanitized = sanitize_resume_chunks(
            [c.model_dump() for c in patch.resume_chunks]
        )
        resume.resume_chunks = sanitized
        resume.parsed_profile = _build_parsed_profile(sanitized)
    if profile_changed:
        resume.parsed_profile = _sanitize_profile_dict(patch.parsed_profile)

    if chunks_changed or profile_changed:
        await db.execute(
            delete(ResumeEmbedding).where(ResumeEmbedding.resume_id == resume_id)
        )
        if embedding_provider is not None:
            outbound_text = build_outbound_resume_text(resume.resume_chunks or [])
            skills = (resume.parsed_profile or {}).get("extracted_skills") or []
            if skills and isinstance(skills, list):
                skill_line = "、".join(str(s) for s in skills if s)
                if skill_line:
                    outbound_text = (
                        f"{outbound_text}\n技能：{skill_line}"
                        if outbound_text
                        else f"技能：{skill_line}"
                    )
            if outbound_text:
                vec = await embed_single_text(embedding_provider, outbound_text)
                db.add(
                    ResumeEmbedding(
                        resume_id=resume.id,
                        chunk_id="outbound_summary",
                        section_type="outbound",
                        model_name=getattr(
                            embedding_provider, "model", settings.embedding_model
                        ),
                        embedding=vec,
                    )
                )

    await db.commit()
    emb_exists = (
        await db.execute(
            select(ResumeEmbedding.id).where(ResumeEmbedding.resume_id == resume_id)
        )
    ).first()
    return _to_resume_detail(resume, vectorized=(emb_exists is not None))


@router.post("/{resume_id}/reparse", response_model=ResumeDetailResponse)
async def reparse_resume(
    resume_id: uuid.UUID,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    embedding_provider: EmbeddingProvider | None = Depends(
        get_resume_embedding_provider
    ),
    settings: Settings = Depends(get_settings),
) -> ResumeDetailResponse:
    """Re-segment an existing resume's chunks with the upgraded heading & skill extractor."""
    t0 = time.perf_counter()
    resume = (
        await db.execute(
            select(Resume).where(Resume.id == resume_id, Resume.user_id == user.id)
        )
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(status_code=404, detail=f"Resume {resume_id} not found")

    resegmented_chunks, _ = await asyncio.to_thread(
        resegment_resume_chunks, resume.resume_chunks or []
    )
    sanitized = sanitize_resume_chunks([c.to_dict() for c in resegmented_chunks])
    resume.resume_chunks = sanitized
    resume.parsed_profile = _build_parsed_profile(sanitized)

    await db.execute(
        delete(ResumeEmbedding).where(ResumeEmbedding.resume_id == resume_id)
    )
    vectorized = False
    if embedding_provider is not None:
        outbound_text = build_outbound_resume_text(sanitized)
        if outbound_text:
            vec = await embed_single_text(embedding_provider, outbound_text)
            db.add(
                ResumeEmbedding(
                    resume_id=resume.id,
                    chunk_id="outbound_summary",
                    section_type="outbound",
                    model_name=getattr(
                        embedding_provider, "model", settings.embedding_model
                    ),
                    embedding=vec,
                )
            )
            vectorized = True

    await db.commit()
    await record_ai_usage_safe(
        db,
        user_id=user.user_id or user.id,
        feature="resume_parse",
        status="success",
        latency_ms=int((time.perf_counter() - t0) * 1000),
        action_detail="reparse",
    )
    return _to_resume_detail(resume, vectorized=vectorized)


@router.delete("/{resume_id}", response_model=ResumeDeleteResponse)
async def delete_resume(
    resume_id: uuid.UUID,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ResumeDeleteResponse:
    resume = (
        await db.execute(
            select(Resume).where(Resume.id == resume_id, Resume.user_id == user.id)
        )
    ).scalar_one_or_none()
    if resume is None:
        raise HTTPException(status_code=404, detail=f"Resume {resume_id} not found")

    was_active = bool(resume.is_active)
    result = await atomic_delete_resume(
        resume_id=resume_id,
        db_session=db,
        stored_file_path=None,
    )

    new_active_resume_id: str | None = None
    if was_active:
        fallback = (
            await db.execute(
                select(Resume)
                .where(Resume.user_id == user.id)
                .order_by(Resume.created_at.desc())
                .limit(1)
            )
        ).scalars().first()
        if fallback is not None:
            fallback.is_active = True
            await db.commit()
            new_active_resume_id = str(fallback.id)

    return ResumeDeleteResponse(
        **result,
        new_active_resume_id=new_active_resume_id,
    )
