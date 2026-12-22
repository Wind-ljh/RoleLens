"""Add admin analytics event tables (`page_view_events` and `ai_usage_events`).

Revision ID: 0009_admin_analytics
Revises: 0008_phase5j_email_refresh
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_admin_analytics"
down_revision: str | None = "0008_phase5j_email_refresh"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "page_view_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("visitor_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("path", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_page_view_events_date_visitor",
        "page_view_events",
        ["event_date", "visitor_id"],
        unique=False,
    )
    op.create_index(
        "ix_page_view_events_date_path",
        "page_view_events",
        ["event_date", "path"],
        unique=False,
    )
    op.create_index(
        "ix_page_view_events_created_at",
        "page_view_events",
        ["created_at"],
        unique=False,
    )

    op.create_table(
        "ai_usage_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("feature", sa.String(length=64), nullable=False),
        sa.Column("action_detail", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ai_usage_events_date_feature",
        "ai_usage_events",
        ["event_date", "feature"],
        unique=False,
    )
    op.create_index(
        "ix_ai_usage_events_user_date",
        "ai_usage_events",
        ["user_id", "event_date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_ai_usage_events_user_date", table_name="ai_usage_events")
    op.drop_index("ix_ai_usage_events_date_feature", table_name="ai_usage_events")
    op.drop_table("ai_usage_events")

    op.drop_index("ix_page_view_events_created_at", table_name="page_view_events")
    op.drop_index("ix_page_view_events_date_path", table_name="page_view_events")
    op.drop_index("ix_page_view_events_date_visitor", table_name="page_view_events")
    op.drop_table("page_view_events")
