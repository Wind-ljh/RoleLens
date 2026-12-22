"""Pydantic v2 contracts for product support feedback and internal adoption review."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ProductFeedbackSubmitCategory = Literal["bug_report", "feature_request", "other"]
ProductFeedbackCategory = str
ProductFeedbackStatus = Literal[
    "pending", "approved", "rejected", "adopted", "resolved", "dismissed"
]
ProductFeedbackDecision = Literal["adopted", "resolved", "dismissed"]


class ProductFeedbackCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: ProductFeedbackSubmitCategory
    details: str
    want_email_followup: bool = False
    contact_email: str | None = Field(default=None, max_length=255)
    page_context: str | None = Field(default=None, max_length=255)


class ProductFeedbackItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    category: ProductFeedbackCategory
    details: str
    want_email_followup: bool
    contact_email: str | None = None
    page_context: str | None = None
    status: ProductFeedbackStatus
    credits_awarded: int
    admin_note: str | None = None
    admin_reply: str | None = None
    reviewed_by: uuid.UUID | None = None
    reviewed_at: datetime | None = None
    created_at: datetime


class ProductFeedbackListResponse(BaseModel):
    total: int
    items: list[ProductFeedbackItem] = Field(default_factory=list)


class ProductFeedbackReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ProductFeedbackDecision
    credits_to_award: int | None = Field(default=None, ge=0, le=50)
    admin_note: str | None = Field(default=None, max_length=1000)


class ProductFeedbackReviewResponse(ProductFeedbackItem):
    current_credits: int
