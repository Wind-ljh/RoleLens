"""Phase 5A: add daily free advanced quota, delivery contact card fields, and search_sessions.

Revision ID: 0005_phase5a_copilot_quota
Revises: 0004_phase4c5_resume_profile
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_phase5a_copilot_quota"
down_revision: str | None = "0004_phase4c5_resume_profile"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_profiles",
        sa.Column(
            "free_daily_advanced_used",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "user_profiles",
        sa.Column("contact_name", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "user_profiles",
        sa.Column("contact_email", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "user_profiles",
        sa.Column("contact_phone", sa.String(length=64), nullable=True),
    )

    op.create_table(
        "search_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("user_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "search_context",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "pending_profile_patch",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "mock_interview_state",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "history_messages",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_search_sessions_user_id", "search_sessions", ["user_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_search_sessions_user_id", table_name="search_sessions")
    op.drop_table("search_sessions")

    op.drop_column("user_profiles", "contact_phone")
    op.drop_column("user_profiles", "contact_email")
    op.drop_column("user_profiles", "contact_name")
    op.drop_column("user_profiles", "free_daily_advanced_used")
