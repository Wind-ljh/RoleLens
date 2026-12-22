"""Pydantic v2 contracts for the admin dual-track review workbench (Phase 5I)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AdminStatusFilter = Literal["pending", "approved", "rejected", "all"]
AdminReviewDecision = Literal["approve", "reject"]


class AdminPendingSummaryResponse(BaseModel):
    pending_feedback_count: int
    pending_interview_count: int
    total_pending: int


class AdminReviewDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: AdminReviewDecision
    admin_reply: str | None = Field(default=None, max_length=1000)


class AdminFeedbackItem(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    submitter_email: str | None = None
    submitter_nickname: str | None = None
    category: str
    details: str
    want_email_followup: bool
    contact_email: str | None = None
    page_context: str | None = None
    status: str
    admin_reply: str | None = None
    rewarded_credits: int = 0
    reviewed_by: uuid.UUID | None = None
    reviewed_at: datetime | None = None
    created_at: datetime


class AdminFeedbackListResponse(BaseModel):
    total: int
    pending_count: int
    items: list[AdminFeedbackItem] = Field(default_factory=list)


class AdminFeedbackReviewResponse(AdminFeedbackItem):
    submitter_credits: int


class AdminInterviewItem(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    submitter_email: str | None = None
    submitter_nickname: str | None = None
    company_name: str
    job_title: str
    interview_round: str
    question_type: str
    question_text: str
    answer_hint: str | None = None
    status: str
    admin_reply: str | None = None
    rewarded_credits: int = 0
    reviewed_by: uuid.UUID | None = None
    reviewed_at: datetime | None = None
    created_at: datetime


class AdminInterviewListResponse(BaseModel):
    total: int
    pending_count: int
    items: list[AdminInterviewItem] = Field(default_factory=list)


class AdminInterviewReviewResponse(AdminInterviewItem):
    submitter_credits: int
