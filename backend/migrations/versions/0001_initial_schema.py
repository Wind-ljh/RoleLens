"""Initial universal JobPilot schema (11 core tables + pgvector 1024d).

Revision ID: 0001_initial_schema
Revises: None
Create Date: 2026-12-05
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # 1. source_checkpoints
    op.create_table(
        "source_checkpoints",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_name", sa.String(length=64), nullable=False),
        sa.Column("channel", sa.String(length=64), nullable=False),
        sa.Column("endpoint_url", sa.Text(), nullable=False),
        sa.Column("etag", sa.String(length=255), nullable=True),
        sa.Column("last_modified", sa.String(length=255), nullable=True),
        sa.Column("last_published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_name",
            "channel",
            name="uq_source_checkpoints_source_channel",
        ),
    )

    # 2. jobs (no rigid unique key on title/company; nullable fields for pending extraction)
    op.create_table(
        "jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=True),
        sa.Column("city", sa.String(length=128), nullable=True),
        sa.Column("category", sa.String(length=128), nullable=True),
        sa.Column("source_type", sa.String(length=64), nullable=False),
        sa.Column(
            "extraction_status",
            sa.String(length=32),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("employment_type", sa.String(length=64), nullable=True),
        sa.Column("degree_requirement", sa.String(length=64), nullable=True),
        sa.Column("recruitment_batch", sa.String(length=64), nullable=True),
        sa.Column("graduation_cohort", sa.String(length=64), nullable=True),
        sa.Column("salary_raw", sa.String(length=128), nullable=True),
        sa.Column("salary_min", sa.Integer(), nullable=True),
        sa.Column("salary_max", sa.Integer(), nullable=True),
        sa.Column("description_clean", sa.Text(), nullable=False),
        sa.Column("description_chunks", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("extracted_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_jobs_category", "jobs", ["category"], unique=False)
    op.create_index("ix_jobs_source_type", "jobs", ["source_type"], unique=False)
    op.create_index("ix_jobs_extraction_status", "jobs", ["extraction_status"], unique=False)
    op.create_index("ix_jobs_published_at", "jobs", ["published_at"], unique=False)

    # 3. job_sources (no direct job_id FK; M:N via job_source_links)
    op.create_table(
        "job_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_platform", sa.String(length=64), nullable=False),
        sa.Column("source_channel", sa.String(length=64), nullable=False),
        sa.Column("external_job_id", sa.String(length=128), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("url_hash", sa.String(length=64), nullable=False),
        sa.Column("raw_title", sa.String(length=512), nullable=False),
        sa.Column("raw_content", sa.Text(), nullable=False),
        sa.Column("raw_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_platform",
            "external_job_id",
            name="uq_job_sources_platform_external_id",
        ),
    )
    op.create_index("ix_job_sources_url_hash", "job_sources", ["url_hash"], unique=False)
    op.create_index("ix_job_sources_content_hash", "job_sources", ["content_hash"], unique=False)
    op.create_index("ix_job_sources_published_at", "job_sources", ["published_at"], unique=False)

    # 4. skills
    op.create_table(
        "skills",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("canonical_name", sa.String(length=128), nullable=False),
        sa.Column("domain", sa.String(length=64), nullable=True),
        sa.Column(
            "aliases",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "protect_in_tokenizer",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_skills_canonical_name"), "skills", ["canonical_name"], unique=True
    )
    op.create_index("ix_skills_domain", "skills", ["domain"], unique=False)

    # 5. resumes
    op.create_table(
        "resumes",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("file_type", sa.String(length=32), nullable=False),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("major", sa.String(length=128), nullable=True),
        sa.Column("graduation_cohort", sa.String(length=64), nullable=True),
        sa.Column(
            "resume_chunks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("parsed_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_resumes_file_hash", "resumes", ["file_hash"], unique=False)

    # 6. llm_trace_logs
    op.create_table(
        "llm_trace_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trace_type", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=True),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_llm_trace_logs_trace_type", "llm_trace_logs", ["trace_type"], unique=False)
    op.create_index("ix_llm_trace_logs_target_id", "llm_trace_logs", ["target_id"], unique=False)

    # 7. job_source_links (M:N composite PK)
    op.create_table(
        "job_source_links",
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "is_primary",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_id"], ["job_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("job_id", "source_id"),
    )

    # 8. job_versions
    op.create_table(
        "job_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("raw_title", sa.String(length=512), nullable=False),
        sa.Column("raw_content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["source_id"], ["job_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_id", "version_no", name="uq_job_versions_source_version"
        ),
    )
    op.create_index("ix_job_versions_source_id", "job_versions", ["source_id"], unique=False)
    op.create_index("ix_job_versions_content_hash", "job_versions", ["content_hash"], unique=False)

    # 9. job_embeddings (1024-d BAAI/bge-m3)
    op.create_table(
        "job_embeddings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "job_id",
            "chunk_id",
            "model_name",
            name="uq_job_embeddings_job_chunk_model",
        ),
    )
    op.create_index("ix_job_embeddings_job_id", "job_embeddings", ["job_id"], unique=False)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_job_embeddings_vector_hnsw "
        "ON job_embeddings USING hnsw (embedding vector_cosine_ops)"
    )

    # 10. job_skills
    op.create_table(
        "job_skills",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("skill_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("raw_skill_name", sa.String(length=128), nullable=False),
        sa.Column(
            "is_required",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("evidence_quote", sa.Text(), nullable=True),
        sa.Column("chunk_id", sa.String(length=64), nullable=True),
        sa.Column("start_offset", sa.Integer(), nullable=True),
        sa.Column("end_offset", sa.Integer(), nullable=True),
        sa.Column(
            "verification_status",
            sa.String(length=32),
            server_default=sa.text("'unverified'"),
            nullable=False,
        ),
        sa.Column("verification_tier", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["skill_id"], ["skills.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_job_skills_job_id", "job_skills", ["job_id"], unique=False)
    op.create_index("ix_job_skills_skill_id", "job_skills", ["skill_id"], unique=False)

    # 11. resume_embeddings (1024-d BAAI/bge-m3)
    op.create_table(
        "resume_embeddings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("resume_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_id", sa.String(length=64), nullable=False),
        sa.Column("section_type", sa.String(length=64), nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["resume_id"], ["resumes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "resume_id",
            "chunk_id",
            "model_name",
            name="uq_resume_embeddings_resume_chunk_model",
        ),
    )
    op.create_index(
        "ix_resume_embeddings_resume_id", "resume_embeddings", ["resume_id"], unique=False
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_resume_embeddings_vector_hnsw "
        "ON resume_embeddings USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.drop_table("resume_embeddings")
    op.drop_table("job_skills")
    op.drop_table("job_embeddings")
    op.drop_table("job_versions")
    op.drop_table("job_source_links")
    op.drop_table("llm_trace_logs")
    op.drop_table("resumes")
    op.drop_table("skills")
    op.drop_table("job_sources")
    op.drop_table("jobs")
    op.drop_table("source_checkpoints")
