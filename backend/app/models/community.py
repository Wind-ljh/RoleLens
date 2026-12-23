"""Community-contributed interview questions and product support feedback models."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.core.database import Base


class CompanyInterviewQuestion(Base):
    """User-contributed real interview questions with anti-spam hash & daily reward tracking."""

    __tablename__ = "company_interview_questions"
    __table_args__ = (
        UniqueConstraint("question_hash", name="uq_company_interview_questions_hash"),
        Index("ix_company_interview_questions_user_id", "user_id"),
        Index("ix_company_interview_questions_norm_company", "normalized_company_name"),
        Index("ix_company_interview_questions_created_at", "created_at"),
        Index("ix_questions_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    job_title: Mapped[str] = mapped_column(String(255), nullable=False)
    # 'first' | 'second' | 'third' | 'hr' | 'written_test'
    interview_round: Mapped[str] = mapped_column(String(32), nullable=False)
    # 'algorithm' | 'fundamentals' | 'project' | 'system_design' | 'behavioral'
    question_type: Mapped[str] = mapped_column(String(32), nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    answer_hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    question_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    credits_awarded: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # 'pending' | 'published' | 'approved' | 'rejected'
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default=text("'pending'")
    )
    admin_reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProductFeedback(Base):
    """Independent product support & adoption feedback loop (separate from job user_feedback)."""

    __tablename__ = "product_feedback"
    __table_args__ = (
        Index("ix_product_feedback_user_id", "user_id"),
        Index("ix_product_feedback_status", "status"),
        Index("ix_product_feedback_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 'bug_report' | 'feature_request' | 'ux_feedback' | 'billing_credits' | 'other'
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    details: Mapped[str] = mapped_column(Text, nullable=False)
    want_email_followup: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    page_context: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # 'pending' | 'approved' | 'rejected' | 'adopted' | 'resolved' | 'dismissed'
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default=text("'pending'")
    )
    credits_awarded: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
