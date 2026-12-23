"""Indexes for active jobs, saved jobs and interview review queues."""

from alembic import op
import sqlalchemy as sa

revision = "0010_read_path_indexes"
down_revision = "0009_admin_analytics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    active = sa.text("is_active IS TRUE")
    op.create_index(
        "ix_jobs_active_title_trgm", "jobs", ["title"],
        postgresql_using="gin", postgresql_ops={"title": "gin_trgm_ops"},
        postgresql_where=active,
    )
    op.create_index(
        "ix_jobs_active_company", "jobs", [sa.text("lower(trim(company_name))")],
        postgresql_where=active,
    )
    op.create_index("ix_jobs_active_updated", "jobs", ["updated_at"], postgresql_where=active)
    op.create_index("ix_job_source_links_source_job", "job_source_links", ["source_id", "job_id"])
    op.create_index("ix_feedback_user_action_created", "user_feedback", ["user_id", "action", "created_at"])
    op.create_index("ix_questions_status_created", "company_interview_questions", ["status", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_questions_status_created", table_name="company_interview_questions")
    op.drop_index("ix_feedback_user_action_created", table_name="user_feedback")
    op.drop_index("ix_job_source_links_source_job", table_name="job_source_links")
    op.drop_index("ix_jobs_active_updated", table_name="jobs")
    op.drop_index("ix_jobs_active_company", table_name="jobs")
    op.drop_index("ix_jobs_active_title_trgm", table_name="jobs")
