"""Phase 5I: add users.role and review audit fields on feedback & interview submissions.

Revision ID: 0007_phase5i_admin_rbac_review
Revises: 0006_phase5c_auth_multi_user
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_phase5i_admin_rbac_review"
down_revision: str | None = "0006_phase5c_auth_multi_user"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "role",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'user'"),
        ),
    )
    op.add_column(
        "product_feedback",
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "company_interview_questions",
        sa.Column("admin_reply", sa.Text(), nullable=True),
    )
    op.add_column(
        "company_interview_questions",
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "company_interview_questions",
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.alter_column(
        "company_interview_questions",
        "status",
        server_default=sa.text("'pending'"),
    )


def downgrade() -> None:
    op.alter_column(
        "company_interview_questions",
        "status",
        server_default=sa.text("'published'"),
    )
    op.drop_column("company_interview_questions", "reviewed_at")
    op.drop_column("company_interview_questions", "reviewed_by")
    op.drop_column("company_interview_questions", "admin_reply")
    op.drop_column("product_feedback", "reviewed_by")
    op.drop_column("users", "role")
