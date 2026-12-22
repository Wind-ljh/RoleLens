"""Privacy-isolated resume and resume_embeddings ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base


class Resume(Base):
    """Parsed student resume with structured section chunks (never logged to application logs)."""

    __tablename__ = "resumes"
    __table_args__ = (
        Index("ix_resumes_file_hash", "file_hash"),
        Index("ix_resumes_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Multi-user owner (NOT NULL enforced in PostgreSQL by migration 0006)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="CASCADE"),
        nullable=True,
    )
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(32), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    major: Mapped[str | None] = mapped_column(String(128), nullable=True)
    graduation_cohort: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    resume_chunks: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    parsed_profile: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    embeddings: Mapped[list[ResumeEmbedding]] = relationship(
        "ResumeEmbedding", back_populates="resume", cascade="all, delete-orphan"
    )


class ResumeEmbedding(Base):
    """1024-dimensional dense vector index (BAAI/bge-m3) for resume chunks."""

    __tablename__ = "resume_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "resume_id",
            "chunk_id",
            "model_name",
            name="uq_resume_embeddings_resume_chunk_model",
        ),
        Index("ix_resume_embeddings_resume_id", "resume_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    resume_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("resumes.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_id: Mapped[str] = mapped_column(String(64), nullable=False)
    section_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="BAAI/bge-m3"
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(1024), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    resume: Mapped[Resume] = relationship("Resume", back_populates="embeddings")
