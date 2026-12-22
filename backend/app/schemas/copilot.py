"""Pydantic v2 contracts for Phase 5A Copilot Agent, SSE cards, and SearchContext."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CopilotActionType = Literal[
    "auto",
    "search",
    "job_diagnose",
    "tailor_resume",
    "skill_gap",
    "interview_sprint",
    "question_star",
    "mock_interview",
    "cover_letter",
    "general_qa",
]


class SearchContext(BaseModel):
    """Explicit multi-turn job search state persisted in `search_sessions`."""

    city: str | None = None
    category: str | None = None
    job_type: str | None = None
    published_within_days: int | None = Field(default=None, ge=1, le=365)
    max_internship_months: int | None = Field(default=None, ge=1, le=24)
    source_platform: str | None = None
    keyword: str | None = None


class SearchContextPatch(BaseModel):
    """Three-state partial patch using Pydantic v2 `model_fields_set`.

    - Field omitted: keep existing value.
    - Field set to a non-null value: update to new value.
    - Field explicitly set to `null`: clear this filter dimension.
    """

    model_config = ConfigDict(extra="forbid")

    city: str | None = None
    category: str | None = None
    job_type: str | None = None
    published_within_days: int | None = Field(default=None, ge=1, le=365)
    max_internship_months: int | None = Field(default=None, ge=1, le=24)
    source_platform: str | None = None
    keyword: str | None = None


class CopilotChatRequest(BaseModel):
    """Request payload for `POST /api/copilot/chat/stream`."""

    model_config = ConfigDict(extra="forbid")

    session_id: uuid.UUID | None = None
    message: str = Field(default="", max_length=4000)
    action_type: CopilotActionType
    job_id: uuid.UUID | None = None
    resume_id: uuid.UUID | None = None
    company_name: str | None = Field(default=None, max_length=255)
    question_id: uuid.UUID | None = None
    mock_question: str | None = Field(default=None, max_length=2000)
    draft_text: str | None = Field(default=None, max_length=8000)
    search_patch: SearchContextPatch | None = None
    include_study_plan: bool = False
    is_followup: bool = False
    reset_mock: bool = False


class QuotaEventPayload(BaseModel):
    """SSE `quota` event payload returned after atomic deduction."""

    credits: int
    free_daily_advanced_remaining: int
    used_free_daily_quota: bool
    daily_llm_calls: int
    daily_quota_limit: int
    free_daily_basic_remaining: int = 0
    free_daily_basic_limit: int = 20
    used_credit_rollover: bool = False
    is_unlimited: bool = False
    notice: str | None = None


class ZeroResultRelaxOption(BaseModel):
    """Read-only single-dimension relaxation suggestion computed via COUNT(DISTINCT jobs.id)."""

    field: str
    label: str
    current_value: Any
    resulting_count: int
    apply_patch: dict[str, Any]


class ZeroResultCardPayload(BaseModel):
    card_type: Literal["zero_result"] = "zero_result"
    current_context: dict[str, Any]
    total_matched: int = 0
    message: str
    relaxation_options: list[ZeroResultRelaxOption] = Field(default_factory=list)


class SearchResultSummaryItem(BaseModel):
    job_id: str
    title: str
    company_name: str | None = None
    city: str | None = None
    category: str | None = None
    salary_raw: str | None = None
    days_since_published: int | None = None


class SearchResultCardPayload(BaseModel):
    card_type: Literal["search_results"] = "search_results"
    current_context: dict[str, Any]
    total_matched: int
    items: list[SearchResultSummaryItem] = Field(default_factory=list)
    exploration_suggestions: list[str] = Field(default_factory=list)


class JobDiagnoseCardPayload(BaseModel):
    card_type: Literal["job_diagnose"] = "job_diagnose"
    job_id: str
    title: str
    company_name: str | None = None
    match_percent: int
    matched_skills: list[str] = Field(default_factory=list)
    missing_required_skills: list[str] = Field(default_factory=list)
    missing_preferred_skills: list[str] = Field(default_factory=list)
    gate_summary: list[dict[str, Any]] = Field(default_factory=list)


class ResumeDiffItem(BaseModel):
    original_text: str
    suggested_text: str
    matched_jd_evidence: str
    reason: str = ""
    fact_check_passed: bool = True
    blocked_terms: list[str] = Field(default_factory=list)
    warning: str | None = None


class ResumeDiffCardPayload(BaseModel):
    card_type: Literal["resume_diff"] = "resume_diff"
    job_id: str | None = None
    resume_id: str | None = None
    all_checks_passed: bool = True
    items: list[ResumeDiffItem] = Field(default_factory=list)


class SkillGapItem(BaseModel):
    skill_name: str
    required_count: int
    valid_job_count: int
    ratio: float


class SkillGapResponse(BaseModel):
    """Deterministic cross-job common skill gap check (silent unless thresholds are met)."""

    triggered: bool = False
    valid_job_count: int = 0
    threshold_min_jobs: int = 3
    threshold_min_required: int = 3
    items: list[SkillGapItem] = Field(default_factory=list)
    message: str | None = None


class SkillGapCardPayload(BaseModel):
    card_type: Literal["skill_gap"] = "skill_gap"
    triggered: bool
    valid_job_count: int
    items: list[SkillGapItem] = Field(default_factory=list)
    study_plan: list[dict[str, Any]] = Field(default_factory=list)


class InterviewSprintItem(BaseModel):
    rank: int
    topic: str
    risk_level: Literal["high", "medium", "low"] = "high"
    source_hint: str = ""
    prep_action: str = ""


class InterviewSprintCardPayload(BaseModel):
    card_type: Literal["interview_sprint"] = "interview_sprint"
    company_name: str
    question_count_used: int = 0
    items: list[InterviewSprintItem] = Field(default_factory=list)


class QuestionStarCardPayload(BaseModel):
    card_type: Literal["question_star"] = "question_star"
    question_text: str
    situation: str
    task: str
    action: str
    result: str
    followup_questions: list[str] = Field(default_factory=list)


class MockInterviewCardPayload(BaseModel):
    card_type: Literal["mock_interview"] = "mock_interview"
    round: int
    max_rounds: int = 3
    is_final: bool = False
    already_completed: bool = False
    interviewer_prompt: str = ""
    score: int | None = None
    strengths: list[str] = Field(default_factory=list)
    missed_points: list[str] = Field(default_factory=list)
    summary: str = ""


class CoverLetterCardPayload(BaseModel):
    card_type: Literal["cover_letter"] = "cover_letter"
    job_id: str | None = None
    job_title: str | None = None
    company_name: str | None = None
    recipient_email: str | None = None
    subject_template: str
    body: str
    placeholders_used: list[str] = Field(default_factory=list)
    is_polished: bool = False
    notice: str = "姓名、邮箱与电话已保留占位符，发送前将在浏览器本地自动回填。"


class SessionStateResponse(BaseModel):
    session_id: uuid.UUID
    version: int
    search_context: dict[str, Any] = Field(default_factory=dict)
    mock_interview_state: dict[str, Any] | None = None
