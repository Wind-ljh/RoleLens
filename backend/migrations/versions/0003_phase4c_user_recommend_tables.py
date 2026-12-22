"""Add Phase 4C user_profiles, recommendation_impressions, and user_feedback tables.

Revision ID: 0003_phase4c_user_recommend_tables
Revises: 0002_phase4a_ingest_columns
Create Date: 2026-12-17
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003_phase4c_user_rec_tables"
down_revision: Union[str, None] = "0002_phase4a_ingest_columns"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. user_profiles
    op.create_table(
        "user_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("education_level", sa.String(length=64), nullable=True),
        sa.Column("graduation_cohort", sa.String(length=64), nullable=True),
        sa.Column(
            "target_cities",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "target_categories",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("available_months", sa.Integer(), nullable=True),
        sa.Column("expected_salary_min", sa.Integer(), nullable=True),
        sa.Column(
            "plan_tier",
            sa.String(length=32),
            server_default=sa.text("'free'"),
            nullable=False,
        ),
        sa.Column(
            "credits",
            sa.Integer(),
            server_default=sa.text("10"),
            nullable=False,
        ),
        sa.Column(
            "daily_llm_calls",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("daily_quota_reset_date", sa.Date(), nullable=True),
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
    op.create_index(
        op.f("ix_user_profiles_email"), "user_profiles", ["email"], unique=True
    )
    op.create_index(
        op.f("ix_user_profiles_username"), "user_profiles", ["username"], unique=True
    )
    op.create_index(
        "ix_user_profiles_plan_tier", "user_profiles", ["plan_tier"], unique=False
    )

    # 2. recommendation_impressions
    op.create_table(
        "recommendation_impressions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resume_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rank_position", sa.Integer(), nullable=False),
        sa.Column("base_score", sa.Float(), nullable=False),
        sa.Column(
            "score_breakdown",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("gate_status", sa.String(length=32), nullable=False),
        sa.Column(
            "reranker_used",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "reranker_fallback",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resume_id"], ["resumes.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["user_profiles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_rec_impressions_session_id",
        "recommendation_impressions",
        ["session_id"],
        unique=False,
    )
    op.create_index(
        "ix_rec_impressions_user_id",
        "recommendation_impressions",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_rec_impressions_resume_id",
        "recommendation_impressions",
        ["resume_id"],
        unique=False,
    )
    op.create_index(
        "ix_rec_impressions_job_id",
        "recommendation_impressions",
        ["job_id"],
        unique=False,
    )

    # 3. user_feedback
    op.create_table(
        "user_feedback",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column(
            "reason_tags",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("saved_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["saved_version_id"], ["job_versions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_user_feedback_user_id", "user_feedback", ["user_id"], unique=False
    )
    op.create_index(
        "ix_user_feedback_job_id", "user_feedback", ["job_id"], unique=False
    )
    op.create_index(
        "ix_user_feedback_action", "user_feedback", ["action"], unique=False
    )


def downgrade() -> None:
    op.drop_table("user_feedback")
    op.drop_table("recommendation_impressions")
    op.drop_table("user_profiles")
