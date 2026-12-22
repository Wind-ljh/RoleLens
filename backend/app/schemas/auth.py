"""Pydantic v2 contracts for email-verified JWT auth & refresh token rotation (Phase 5C/5J)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EmailCodePurpose = Literal["register", "login", "reset_password"]


class SendCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    purpose: EmailCodePurpose


class SendCodeResponse(BaseModel):
    message: str
    cooldown_seconds: int = 60
    expires_in_seconds: int = 300


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=6, max_length=128)
    code: str = Field(..., min_length=6, max_length=6)
    nickname: str | None = Field(default=None, max_length=120)
    remember_me: bool = True


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)
    remember_me: bool = True


class LoginCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    code: str = Field(..., min_length=6, max_length=6)
    remember_me: bool = True


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=255)
    code: str = Field(..., min_length=6, max_length=6)
    new_password: str = Field(..., min_length=6, max_length=128)


class MessageResponse(BaseModel):
    message: str


class AuthMeResponse(BaseModel):
    id: uuid.UUID
    email: str
    nickname: str
    email_verified: bool = True
    onboarding_completed: bool
    role: Literal["user", "admin"] = "user"
    is_unlimited: bool = False
    plan_tier: str
    credits: int
    free_daily_advanced_remaining: int
    daily_llm_calls: int
    daily_quota_limit: int
    free_daily_basic_remaining: int = 20
    free_daily_basic_limit: int = 20
    education_level: str | None = None
    graduation_cohort: str | None = None
    target_cities: list[str] = Field(default_factory=list)
    target_categories: list[str] = Field(default_factory=list)
    target_job_types: list[str] = Field(default_factory=list)
    available_months: int | None = None
    expected_salary_min: int | None = None
    contact_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: AuthMeResponse
