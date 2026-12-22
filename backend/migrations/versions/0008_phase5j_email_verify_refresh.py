"""Phase 5J: email verification codes, anti-abuse rate limits, canonical_email, & refresh tokens.

Revision ID: 0008_phase5j_email_refresh
Revises: 0007_phase5i_admin_rbac_review
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_phase5j_email_refresh"
down_revision: str | None = "0007_phase5i_admin_rbac_review"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _normalize_email(raw_email: str) -> str:
    cleaned = (raw_email or "").strip().lower()
    if "@" not in cleaned:
        return cleaned
    local, domain = cleaned.split("@", 1)
    local = local.split("+", 1)[0]
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def upgrade() -> None:
    # 1. Extend `users` with canonical_email & email_verified (nullable during backfill)
    op.add_column(
        "users",
        sa.Column("canonical_email", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "email_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    # Backfill existing accounts and mark legacy accounts as verified so none are locked out
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, email FROM users")).fetchall()
    seen: set[str] = set()
    for uid, email in rows:
        canon = _normalize_email(str(email or ""))
        if canon in seen:
            raise RuntimeError(
                f"Duplicate canonical_email detected during migration backfill: {canon}"
            )
        seen.add(canon)
        bind.execute(
            sa.text(
                "UPDATE users SET canonical_email = :canon, email_verified = true WHERE id = :uid"
            ),
            {"canon": canon, "uid": uid},
        )

    op.alter_column("users", "canonical_email", nullable=False)
    op.create_index("ix_users_canonical_email", "users", ["canonical_email"], unique=True)

    # 2. `email_verification_codes`
    op.create_table(
        "email_verification_codes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("canonical_email", sa.String(length=255), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("code_hash", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("5"),
        ),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("request_ip", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_email_verification_codes_canonical_purpose_created",
        "email_verification_codes",
        ["canonical_email", "purpose", "created_at"],
        unique=False,
    )

    # 3. `auth_rate_limits`
    op.create_table(
        "auth_rate_limits",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_auth_rate_limits_ip_action_created",
        "auth_rate_limits",
        ["ip", "action", "created_at"],
        unique=False,
    )

    # 4. `user_refresh_tokens`
    op.create_table(
        "user_refresh_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("device_info", sa.String(length=255), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_user_refresh_tokens_token_hash",
        "user_refresh_tokens",
        ["token_hash"],
        unique=True,
    )
    op.create_index(
        "ix_user_refresh_tokens_user_id",
        "user_refresh_tokens",
        ["user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_user_refresh_tokens_user_id", table_name="user_refresh_tokens")
    op.drop_index("ix_user_refresh_tokens_token_hash", table_name="user_refresh_tokens")
    op.drop_table("user_refresh_tokens")

    op.drop_index("ix_auth_rate_limits_ip_action_created", table_name="auth_rate_limits")
    op.drop_table("auth_rate_limits")

    op.drop_index(
        "ix_email_verification_codes_canonical_purpose_created",
        table_name="email_verification_codes",
    )
    op.drop_table("email_verification_codes")

    op.drop_index("ix_users_canonical_email", table_name="users")
    op.drop_column("users", "email_verified")
    op.drop_column("users", "canonical_email")
