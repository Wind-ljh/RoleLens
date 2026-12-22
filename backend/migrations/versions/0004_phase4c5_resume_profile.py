"""Phase 4C.5: resume/profile extensions, company_interview_questions, and product_feedback.

Revision ID: 0004_phase4c5_resume_profile
Revises: 0003_phase4c_user_rec_tables
Create Date: 2026-12-18
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_phase4c5_resume_profile"
down_revision: Union[str, None] = "0003_phase4c_user_rec_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "resumes",
        sa.Column("version_label", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "resumes",
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "user_profiles",
        sa.Column(
            "target_job_types",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )

    op.create_table(
        "company_interview_questions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("normalized_company_name", sa.String(length=255), nullable=False),
        sa.Column("job_title", sa.String(length=255), nullable=False),
        sa.Column("interview_round", sa.String(length=32), nullable=False),
        sa.Column("question_type", sa.String(length=32), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("answer_hint", sa.Text(), nullable=True),
        sa.Column("question_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "credits_awarded",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'published'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("question_hash", name="uq_company_interview_questions_hash"),
    )
    op.create_index(
        "ix_company_interview_questions_user_id",
        "company_interview_questions",
        ["user_id"],
    )
    op.create_index(
        "ix_company_interview_questions_norm_company",
        "company_interview_questions",
        ["normalized_company_name"],
    )
    op.create_index(
        "ix_company_interview_questions_created_at",
        "company_interview_questions",
        ["created_at"],
    )

    op.create_table(
        "product_feedback",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column(
            "want_email_followup",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("contact_email", sa.String(length=255), nullable=True),
        sa.Column("page_context", sa.String(length=255), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "credits_awarded",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("admin_note", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_product_feedback_user_id", "product_feedback", ["user_id"])
    op.create_index("ix_product_feedback_status", "product_feedback", ["status"])
    op.create_index(
        "ix_product_feedback_created_at", "product_feedback", ["created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_product_feedback_created_at", table_name="product_feedback")
    op.drop_index("ix_product_feedback_status", table_name="product_feedback")
    op.drop_index("ix_product_feedback_user_id", table_name="product_feedback")
    op.drop_table("product_feedback")

    op.drop_index(
        "ix_company_interview_questions_created_at",
        table_name="company_interview_questions",
    )
    op.drop_index(
        "ix_company_interview_questions_norm_company",
        table_name="company_interview_questions",
    )
    op.drop_index(
        "ix_company_interview_questions_user_id",
        table_name="company_interview_questions",
    )
    op.drop_table("company_interview_questions")

    op.drop_column("user_profiles", "target_job_types")
    op.drop_column("resumes", "is_active")
    op.drop_column("resumes", "version_label")
