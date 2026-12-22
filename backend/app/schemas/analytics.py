"""Pydantic v2 contracts for anonymous pageview tracking & admin analytics dashboard."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AIFeatureKey = Literal["resume_parse", "job_match", "copilot_chat", "mock_interview"]


class PageViewTrackRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    visitor_id: str = Field(..., min_length=4, max_length=64)
    path: str = Field(..., min_length=1, max_length=255)


class PageViewTrackResponse(BaseModel):
    accepted: bool
    reason: str | None = None


class AnalyticsKpiSummary(BaseModel):
    today_pv: int
    yesterday_pv: int
    today_uv: int
    yesterday_uv: int
    total_users: int
    today_new_users: int
    active_users_7d: int
    today_ai_calls: int
    ai_calls_7d: int
    period_ai_calls: int
    active_jobs_count: int
    enabled_sources_count: int


class DailyTrafficPoint(BaseModel):
    date: str
    pv: int
    uv: int


class DailyAIBreakdown(BaseModel):
    resume_parse: int = 0
    job_match: int = 0
    copilot_chat: int = 0
    mock_interview: int = 0


class DailyGrowthAndAIPoint(BaseModel):
    date: str
    new_users: int
    ai_calls: int
    ai_breakdown: DailyAIBreakdown


class TopPageItem(BaseModel):
    path: str
    pv: int
    uv: int


class AIFeatureTotalItem(BaseModel):
    feature: AIFeatureKey
    label: str
    total_calls: int
    success_calls: int
    error_calls: int
    success_rate: float
    avg_latency_ms: int | None = None


class JobPoolSourceItem(BaseModel):
    source_platform: str
    display_name: str
    active_jobs: int


class JobPoolCategoryItem(BaseModel):
    category: str
    label: str
    active_jobs: int


class JobPoolSummary(BaseModel):
    total_active_jobs: int
    enabled_sources_count: int
    by_source: list[JobPoolSourceItem]
    by_category: list[JobPoolCategoryItem]


class AdminAnalyticsOverviewResponse(BaseModel):
    days: int
    timezone: str = "Asia/Shanghai"
    generated_at: datetime
    kpis: AnalyticsKpiSummary
    daily_traffic: list[DailyTrafficPoint]
    daily_growth_and_ai: list[DailyGrowthAndAIPoint]
    top_pages: list[TopPageItem]
    ai_feature_totals: list[AIFeatureTotalItem]
    job_pool_summary: JobPoolSummary
