"""Pydantic v2 contracts for Resume management and UserProfile endpoints."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ResumeChunkItem(BaseModel):
    chunk_id: str
    section: str
    text: str


class ResumeDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    file_name: str
    file_type: str
    file_hash: str
    major: str | None = None
    graduation_cohort: str | None = None
    version_label: str | None = None
    is_active: bool = False
    resume_chunks: list[ResumeChunkItem] = Field(default_factory=list)
    parsed_profile: dict[str, Any] | None = None
    vectorized: bool = False
    created_at: datetime


class ResumeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    file_name: str
    version_label: str | None = None
    is_active: bool = False
    skills_count: int = 0
    created_at: datetime


class ResumeListResponse(BaseModel):
    total: int
    items: list[ResumeSummary] = Field(default_factory=list)


class ResumePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    major: str | None = None
    graduation_cohort: str | None = None
    version_label: str | None = Field(default=None, max_length=120)
    resume_chunks: list[ResumeChunkItem] | None = None
    parsed_profile: dict[str, Any] | None = None


class ResumeTextUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=20, max_length=50_000)
    version_label: str | None = Field(default=None, max_length=120)
    major: str | None = Field(default=None, max_length=120)
    graduation_cohort: str | None = Field(default=None, max_length=64)


class ResumeDeleteResponse(BaseModel):
    resume_id: str
    db_deleted: bool
    file_deleted: bool
    new_active_resume_id: str | None = None


class UserProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    email: str | None = None
    education_level: str | None = None
    graduation_cohort: str | None = None
    onboarding_completed: bool = False
    role: Literal["user", "admin"] = "user"
    is_unlimited: bool = False
    target_cities: list[str] = Field(default_factory=list)
    target_categories: list[str] = Field(default_factory=list)
    target_job_types: list[str] = Field(default_factory=list)
    available_months: int | None = None
    expected_salary_min: int | None = None
    plan_tier: str
    credits: int
    daily_llm_calls: int
    daily_quota_limit: int
    free_daily_advanced_remaining: int = 1
    free_daily_basic_remaining: int = 20
    free_daily_basic_limit: int = 20
    daily_quota_reset_date: date | None = None
    # Isolated delivery contact card fields (never enter retrieval, logs, or LLMs)
    contact_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    created_at: datetime
    updated_at: datetime


class UserProfilePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    education_level: str | None = None
    graduation_cohort: str | None = None
    onboarding_completed: bool | None = None
    target_cities: list[str] | None = None
    target_categories: list[str] | None = None
    target_job_types: list[str] | None = None
    available_months: int | None = Field(default=None, ge=0, le=36)
    expected_salary_min: int | None = Field(default=None, ge=0)
    contact_name: str | None = Field(default=None, max_length=120)
    contact_email: str | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, max_length=64)
