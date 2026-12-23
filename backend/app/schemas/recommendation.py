"""Pydantic v2 contracts for Recommendation Engine, Match Evidence, and Feedback."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.services.apply_channels import ApplyChannels

GateStatus = Literal["pass", "fail", "unknown"]
FeedbackAction = Literal["interested", "not_matched", "saved", "applied"]


class RecommendationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resume_id: uuid.UUID
    top_k: int = Field(default=20, ge=1, le=50)
    offset: int = Field(default=0, ge=0, le=5000)
    city: str | None = None
    category: str | None = None
    source_platform: str | None = None
    keyword: str | None = None
    published_within_days: int | None = Field(default=None, ge=1)


class ScoreBreakdown(BaseModel):
    """Normalized [0, 1] match score components (`S_base = 0.45*S_sem + 0.35*S_skill + 0.20*S_pref`)."""

    match_score: float = Field(..., ge=0.0, le=1.0)
    s_semantic: float = Field(..., ge=0.0, le=1.0)
    s_skill: float = Field(..., ge=0.0, le=1.0)
    s_preference: float = Field(..., ge=0.0, le=1.0)


class GateCheckItem(BaseModel):
    dimension: Literal["education", "graduation_cohort", "min_internship_months"]
    status: GateStatus
    job_requirement: str | None = None
    user_value: str | None = None
    verification_status: str | None = None
    reason: str


class RecommendationItem(BaseModel):
    job_id: uuid.UUID
    title: str
    company_name: str | None = None
    city: str | None = None
    category: str | None = None
    salary_raw: str | None = None
    source_platforms: list[str] = Field(default_factory=list)
    published_at: datetime | None = None
    days_since_published: int | None = None
    is_potentially_stale: bool = False
    match_score: float = Field(..., ge=0.0, le=1.0)
    score_breakdown: ScoreBreakdown
    gate_status: GateStatus
    gate_checks: list[GateCheckItem] = Field(default_factory=list)
    unknown_reasons: list[str] = Field(default_factory=list)
    matched_skills: list[str] = Field(default_factory=list)
    missing_required_skills: list[str] = Field(default_factory=list)
    missing_preferred_skills: list[str] = Field(default_factory=list)


class RecommendationTiming(BaseModel):
    sql_filter_ms: int
    recall_rrf_ms: int
    rerank_ms: int
    scoring_gate_ms: int
    total_ms: int


class RecommendationResponse(BaseModel):
    session_id: uuid.UUID
    primary_items: list[RecommendationItem] = Field(default_factory=list)
    gated_out_items: list[RecommendationItem] = Field(default_factory=list)
    total_matched: int = 0
    total_primary: int = 0
    has_more: bool = False
    reranker_used: bool
    reranker_fallback: bool
    fallback_notice: str | None = None
    cache_hit: bool = False
    timing_ms: RecommendationTiming


class EvidenceHighlightSpan(BaseModel):
    chunk_id: str
    start_offset: int
    end_offset: int
    label: str
    category: Literal["skill", "hard_requirement"]
    verification_status: str
    verification_tier: int | None = None


class AnnotatedJdChunk(BaseModel):
    chunk_id: str
    text: str
    highlights: list[EvidenceHighlightSpan] = Field(default_factory=list)


class MatchedResumeChunk(BaseModel):
    chunk_id: str
    section: str
    text: str
    matched_terms: list[str] = Field(default_factory=list)


class MatchEvidenceDetail(BaseModel):
    job_id: uuid.UUID
    resume_id: uuid.UUID
    title: str
    company_name: str | None = None
    score_breakdown: ScoreBreakdown
    gate_status: GateStatus
    gate_checks: list[GateCheckItem] = Field(default_factory=list)
    matched_skills: list[str] = Field(default_factory=list)
    missing_required_skills: list[str] = Field(default_factory=list)
    missing_preferred_skills: list[str] = Field(default_factory=list)
    jd_chunks: list[AnnotatedJdChunk] = Field(default_factory=list)
    resume_chunks: list[MatchedResumeChunk] = Field(default_factory=list)
    apply_channels: ApplyChannels = Field(default_factory=ApplyChannels)


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: uuid.UUID
    action: FeedbackAction
    reason_tags: list[str] = Field(default_factory=list)


class FeedbackResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    job_id: uuid.UUID
    action: FeedbackAction
    reason_tags: list[str] = Field(default_factory=list)
    saved_version_id: uuid.UUID | None = None
    created_at: datetime


class FavoriteJobItem(BaseModel):
    feedback_id: uuid.UUID
    job_id: uuid.UUID
    title: str
    company_name: str | None = None
    city: str | None = None
    salary_raw: str | None = None
    saved_version_id: uuid.UUID | None = None
    latest_version_id: uuid.UUID | None = None
    version_changed: bool = False
    saved_at: datetime


class FavoritesResponse(BaseModel):
    total: int
    items: list[FavoriteJobItem] = Field(default_factory=list)
