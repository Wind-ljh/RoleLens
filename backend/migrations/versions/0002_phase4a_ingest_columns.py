"""Add Phase 4A internal ingest columns (last_verified_active_at, last_success_at, embedding_type).

Revision ID: 0002_phase4a_ingest_columns
Revises: 0001_initial_schema
Create Date: 2026-12-17
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_phase4a_ingest_columns"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "source_checkpoints",
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "jobs",
        sa.Column("quality_score", sa.Float(), nullable=True),
    )
    op.add_column(
        "jobs",
        sa.Column("last_verified_active_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "job_skills",
        sa.Column(
            "requirement_type",
            sa.String(length=32),
            server_default=sa.text("'mandatory'"),
            nullable=False,
        ),
    )
    op.add_column(
        "job_embeddings",
        sa.Column(
            "embedding_type",
            sa.String(length=64),
            server_default=sa.text("'full'"),
            nullable=False,
        ),
    )
    op.drop_constraint(
        "uq_job_embeddings_job_chunk_model", "job_embeddings", type_="unique"
    )
    op.create_unique_constraint(
        "uq_job_embeddings_job_type_chunk_model",
        "job_embeddings",
        ["job_id", "embedding_type", "chunk_id", "model_name"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_job_embeddings_job_type_chunk_model", "job_embeddings", type_="unique"
    )
    op.create_unique_constraint(
        "uq_job_embeddings_job_chunk_model",
        "job_embeddings",
        ["job_id", "chunk_id", "model_name"],
    )
    op.drop_column("job_embeddings", "embedding_type")
    op.drop_column("job_skills", "requirement_type")
    op.drop_column("jobs", "last_verified_active_at")
    op.drop_column("jobs", "quality_score")
    op.drop_column("source_checkpoints", "last_success_at")
