"""Pydantic v2 contracts for the compliant company detail aggregation endpoint."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

InterviewRound = Literal["first", "second", "third", "hr", "written_test"]
InterviewQuestionType = Literal[
    "algorithm", "fundamentals", "project", "system_design", "behavioral"
]


class InterviewQuestionItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    company_name: str
    job_title: str
    interview_round: InterviewRound
    question_type: InterviewQuestionType
    question_text: str
    answer_hint: str | None = None
    credits_awarded: int
    status: str
    created_at: datetime


class InterviewQuestionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_name: str = Field(..., min_length=1, max_length=255)
    job_title: str = Field(..., min_length=1, max_length=255)
    interview_round: InterviewRound
    question_type: InterviewQuestionType
    question_text: str
    answer_hint: str | None = Field(default=None, max_length=2000)


class InterviewQuestionCreateResponse(BaseModel):
    question: InterviewQuestionItem
    credits_awarded: int
    remaining_daily_rewards: int
    current_credits: int
    message: str = "提交成功，管理员审核通过后将自动发放 +2 点"


class CompanyIntroSnippet(BaseModel):
    source_job_id: uuid.UUID
    chunk_id: str
    text: str


class CompanyActiveJobItem(BaseModel):
    id: uuid.UUID
    title: str
    city: str | None = None
    salary_raw: str | None = None
    source_type: str
    published_at: datetime | None = None
    days_since_published: int | None = None
    is_potentially_stale: bool = False


class CommunitySearchLink(BaseModel):
    platform: str
    label: str
    url: str


class CompanyDetailResponse(BaseModel):
    company_name: str
    active_job_count: int
    cities: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    source_platforms: list[str] = Field(default_factory=list)
    intro_snippets: list[CompanyIntroSnippet] = Field(default_factory=list)
    active_jobs: list[CompanyActiveJobItem] = Field(default_factory=list)
    community_search_links: list[CommunitySearchLink] = Field(default_factory=list)
    disclaimer: str
    interview_question_count: int = 0
    interview_questions: list[InterviewQuestionItem] = Field(default_factory=list)


class LatestAlumniShareItem(BaseModel):
    id: uuid.UUID
    company_name: str
    job_title: str
    question_type: InterviewQuestionType
    interview_round: InterviewRound
    question_text_snippet: str
    created_at: datetime
    relative_time: str


class CompanyOverviewItem(BaseModel):
    company_name: str
    normalized_company_name: str
    question_count: int
    recent_30d_count: int
    latest_updated_at: datetime
    category: str | None = None
    active_job_count: int = 0
    desc: str | None = None


class InterviewHubOverviewResponse(BaseModel):
    company_count: int
    question_count: int
    recent_30d_count: int
    latest_shares: list[LatestAlumniShareItem]
    companies: list[CompanyOverviewItem]


class InterviewSearchResultItem(BaseModel):
    id: uuid.UUID
    company_name: str
    job_title: str
    interview_round: InterviewRound
    question_type: InterviewQuestionType
    question_text: str
    created_at: datetime


class InterviewSearchResponse(BaseModel):
    total: int
    companies: list[CompanyOverviewItem]
    questions: list[InterviewSearchResultItem]
