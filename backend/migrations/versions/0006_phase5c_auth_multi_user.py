"""Phase 5C: add users table, JWT auth link, onboarding_completed, and multi-user resume ownership.

Revision ID: 0006_phase5c_auth_multi_user
Revises: 0005_phase5a_copilot_quota
Create Date: 2026-12-20
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_phase5c_auth_multi_user"
down_revision: str | None = "0005_phase5a_copilot_quota"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEMO_USER_ID = "d3e0a000-0000-4000-8000-000000000001"
DEMO_EMAIL = "demo@jobpilot.edu.cn"
DEMO_NICKNAME = "演示同学"
_DEMO_SALT_HEX = "4a6f6250696c6f7444656d6f53616c74"  # fixed salt for deterministic migration


def _demo_scrypt_hash() -> str:
    dk = hashlib.scrypt(
        b"Demo123456",
        salt=bytes.fromhex(_DEMO_SALT_HEX),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    ).hex()
    return f"scrypt${_DEMO_SALT_HEX}${dk}"


def upgrade() -> None:
    # 1. Create `users` table
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("nickname", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    # 2. Add `user_id` & `onboarding_completed` on `user_profiles` (nullable during backfill)
    op.add_column(
        "user_profiles",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "user_profiles",
        sa.Column(
            "onboarding_completed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    # 3. Add `user_id` on `resumes` (nullable during backfill)
    op.add_column(
        "resumes",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index("ix_resumes_user_id", "resumes", ["user_id"], unique=False)

    # 4. Seed default demo account (`demo@jobpilot.edu.cn` / `Demo123456`)
    demo_hash = _demo_scrypt_hash()
    op.execute(
        f"""
        INSERT INTO users (id, email, password_hash, nickname)
        VALUES ('{DEMO_USER_ID}', '{DEMO_EMAIL}', '{demo_hash}', '{DEMO_NICKNAME}')
        ON CONFLICT (email) DO NOTHING;
        """
    )

    # 5. Bind existing `demo_student` profile (if any) to demo user, else create one
    op.execute(
        f"""
        UPDATE user_profiles
        SET user_id = (SELECT id FROM users WHERE email = '{DEMO_EMAIL}' LIMIT 1),
            email = COALESCE(email, '{DEMO_EMAIL}')
        WHERE username = 'demo_student' AND user_id IS NULL;
        """
    )
    op.execute(
        f"""
        INSERT INTO user_profiles (
            id, user_id, email, username, onboarding_completed,
            target_cities, target_categories, target_job_types,
            plan_tier, credits, daily_llm_calls, free_daily_advanced_used
        )
        SELECT
            u.id, u.id, u.email, u.email, false,
            '[]', '[]', '[]',
            'free', 10, 0, 0
        FROM users u
        WHERE u.email = '{DEMO_EMAIL}'
          AND NOT EXISTS (SELECT 1 FROM user_profiles p WHERE p.user_id = u.id);
        """
    )

    # 6. Create matching `users` rows for any other legacy `user_profiles` without `user_id`
    op.execute(
        f"""
        INSERT INTO users (id, email, password_hash, nickname)
        SELECT
            p.id,
            COALESCE(NULLIF(p.email, ''), p.username || '@legacy.jobpilot.local'),
            COALESCE(NULLIF(p.password_hash, ''), '{demo_hash}'),
            COALESCE(NULLIF(p.username, ''), '历史用户')
        FROM user_profiles p
        WHERE p.user_id IS NULL
        ON CONFLICT DO NOTHING;
        """
    )
    op.execute(
        """
        UPDATE user_profiles p
        SET user_id = u.id
        FROM users u
        WHERE p.user_id IS NULL
          AND (u.id = p.id OR (p.email IS NOT NULL AND u.email = p.email));
        """
    )

    # 7. Backfill all existing `resumes` rows to the demo account's `user_profiles.id`
    op.execute(
        f"""
        UPDATE resumes
        SET user_id = (
            SELECT p.id FROM user_profiles p
            JOIN users u ON u.id = p.user_id
            WHERE u.email = '{DEMO_EMAIL}'
            LIMIT 1
        )
        WHERE user_id IS NULL;
        """
    )

    # 8. Enforce NOT NULL, UNIQUE, and FOREIGN KEY constraints cleanly
    op.alter_column("user_profiles", "user_id", nullable=False)
    op.create_unique_constraint("uq_user_profiles_user_id", "user_profiles", ["user_id"])
    op.create_foreign_key(
        "fk_user_profiles_user_id",
        "user_profiles",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.alter_column("resumes", "user_id", nullable=False)
    op.create_foreign_key(
        "fk_resumes_user_id",
        "resumes",
        "user_profiles",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint("fk_resumes_user_id", "resumes", type_="foreignkey")
    op.drop_index("ix_resumes_user_id", table_name="resumes")
    op.drop_column("resumes", "user_id")

    op.drop_constraint("fk_user_profiles_user_id", "user_profiles", type_="foreignkey")
    op.drop_constraint("uq_user_profiles_user_id", "user_profiles", type_="unique")
    op.drop_column("user_profiles", "onboarding_completed")
    op.drop_column("user_profiles", "user_id")

    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
