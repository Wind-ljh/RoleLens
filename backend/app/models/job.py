"""Core job, source, checkpoint, link, version, and embedding ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base

if TYPE_CHECKING:
    from backend.app.models.skill import JobSkill


class SourceCheckpoint(Base):
    """Channel-level incremental scraping watermark & HTTP cache checkpoint."""

    __tablename__ = "source_checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "source_name",
            "channel",
            name="uq_source_checkpoints_source_channel",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    source_name: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(64), nullable=False)
    endpoint_url: Mapped[str] = mapped_column(Text, nullable=False)
    etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_status: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Job(Base):
    """Domain-agnostic normalized job/announcement entity.

    Intentionally avoids rigid unique keys on title/company so multi-job posts
    and cross-batch campus recruitments can coexist cleanly.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_category", "category"),
        Index("ix_jobs_source_type", "source_type"),
        Index("ix_jobs_extraction_status", "extraction_status"),
        Index("ix_jobs_published_at", "published_at"),
        Index(
            "ix_jobs_active_title_trgm", "title", postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"}, postgresql_where=text("is_active IS TRUE"),
        ).ddl_if(dialect="postgresql"),
        Index(
            "ix_jobs_active_company", text("lower(trim(company_name))"),
            postgresql_where=text("is_active IS TRUE"),
        ),
        Index("ix_jobs_active_updated", "updated_at", postgresql_where=text("is_active IS TRUE")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    company_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    category: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # 'single_job' | 'campus_announcement'
    source_type: Mapped[str] = mapped_column(String(64), nullable=False)
    # 'pending' | 'extracted' | 'failed'
    extraction_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )

    employment_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    degree_requirement: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recruitment_batch: Mapped[str | None] = mapped_column(String(64), nullable=True)
    graduation_cohort: Mapped[str | None] = mapped_column(String(64), nullable=True)
    salary_raw: Mapped[str | None] = mapped_column(String(128), nullable=True)
    salary_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    description_clean: Mapped[str] = mapped_column(Text, nullable=False)
    description_chunks: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, nullable=True
    )
    extracted_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_verified_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    source_links: Mapped[list[JobSourceLink]] = relationship(
        "JobSourceLink", back_populates="job", cascade="all, delete-orphan"
    )
    embeddings: Mapped[list[JobEmbedding]] = relationship(
        "JobEmbedding", back_populates="job", cascade="all, delete-orphan"
    )
    job_skills: Mapped[list[JobSkill]] = relationship(
        "JobSkill", back_populates="job", cascade="all, delete-orphan"
    )


class JobSource(Base):
    """Raw scraped posting/announcement record from an external platform.

    Decoupled from single job_id via job_source_links (M:N) to support both
    1-post-to-N-jobs splitting and N-sources-to-1-job deduplication.
    """

    __tablename__ = "job_sources"
    __table_args__ = (
        UniqueConstraint(
            "source_platform",
            "external_job_id",
            name="uq_job_sources_platform_external_id",
        ),
        Index("ix_job_sources_url_hash", "url_hash"),
        Index("ix_job_sources_content_hash", "content_hash"),
        Index("ix_job_sources_published_at", "published_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    source_platform: Mapped[str] = mapped_column(String(64), nullable=False)
    source_channel: Mapped[str] = mapped_column(String(64), nullable=False)
    external_job_id: Mapped[str] = mapped_column(String(128), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    raw_title: Mapped[str] = mapped_column(String(512), nullable=False)
    raw_content: Mapped[str] = mapped_column(Text, nullable=False)
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    job_links: Mapped[list[JobSourceLink]] = relationship(
        "JobSourceLink", back_populates="source", cascade="all, delete-orphan"
    )
    versions: Mapped[list[JobVersion]] = relationship(
        "JobVersion", back_populates="source", cascade="all, delete-orphan"
    )


class JobSourceLink(Base):
    """Many-to-many association between normalized jobs and raw job_sources."""

    __tablename__ = "job_source_links"
    __table_args__ = (Index("ix_job_source_links_source_job", "source_id", "job_id"),)

    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("job_sources.id", ondelete="CASCADE"),
        primary_key=True,
    )
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    job: Mapped[Job] = relationship("Job", back_populates="source_links")
    source: Mapped[JobSource] = relationship("JobSource", back_populates="job_links")


class JobVersion(Base):
    """Immutable content snapshot history when a source posting's content_hash changes."""

    __tablename__ = "job_versions"
    __table_args__ = (
        UniqueConstraint(
            "source_id", "version_no", name="uq_job_versions_source_version"
        ),
        Index("ix_job_versions_source_id", "source_id"),
        Index("ix_job_versions_content_hash", "content_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("job_sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_title: Mapped[str] = mapped_column(String(512), nullable=False)
    raw_content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    source: Mapped[JobSource] = relationship("JobSource", back_populates="versions")


class JobEmbedding(Base):
    """1024-dimensional dense vector index (BAAI/bge-m3) for job representations."""

    __tablename__ = "job_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "job_id",
            "embedding_type",
            "chunk_id",
            "model_name",
            name="uq_job_embeddings_job_type_chunk_model",
        ),
        Index("ix_job_embeddings_job_id", "job_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    embedding_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="full", server_default=text("'full'")
    )
    chunk_id: Mapped[str] = mapped_column(String(64), nullable=False, default="full")
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="BAAI/bge-m3"
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(1024), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    job: Mapped[Job] = relationship("Job", back_populates="embeddings")
