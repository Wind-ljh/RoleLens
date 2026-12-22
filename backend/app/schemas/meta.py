"""Pydantic v2 contracts for source sync waterline and dynamic all-major category metadata."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class SourceWaterlineItem(BaseModel):
    source_name: str
    display_name: str = ""
    channel: str
    endpoint_url: str
    last_success_at: datetime | None = None
    last_run_at: datetime | None = None
    last_published_at: datetime | None = None
    last_status: str | None = None
    active_job_count: int


class CategoryWaterlineItem(BaseModel):
    code: str
    label: str
    active_job_count: int = 0


class SourceWaterlineResponse(BaseModel):
    total_active_jobs: int
    sources: list[SourceWaterlineItem]
    categories: list[CategoryWaterlineItem] = Field(default_factory=list)
    generated_at: datetime


class CreditsPolicyRule(BaseModel):
    key: str
    label: str
    cost_credits: int
    unit: str
    free_daily_trial_eligible: bool = False


class CreditsPolicyResponse(BaseModel):
    initial_credits: int
    free_daily_advanced_quota: int
    feedback_reward_credits: int = 5
    interview_reward_credits: int
    rules: list[CreditsPolicyRule] = Field(default_factory=list)
