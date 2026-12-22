"""Pydantic v2 API response contracts for jobs and associated sources."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from backend.app.services.apply_channels import ApplyChannels


class HealthResponse(BaseModel):
    status: str
    database: str
    pgvector_enabled: bool


class LinkedSourceItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_id: uuid.UUID
    source_platform: str
    source_channel: str
    external_job_id: str
    url: str
    raw_title: str
    content_hash: str
    published_at: datetime | None = None
    fetched_at: datetime
    is_primary: bool


class JobListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    company_name: str | None = None
    city: str | None = None
    category: str | None = None
    source_type: str
    extraction_status: str
    salary_raw: str | None = None
    published_at: datetime | None = None
    days_since_published: int | None = None
    is_potentially_stale: bool = False
    created_at: datetime
    source_platforms: list[str] = Field(default_factory=list)
    primary_source_url: str | None = None


class JobListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[JobListItem]


class JobDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    company_name: str | None = None
    city: str | None = None
    category: str | None = None
    source_type: str
    extraction_status: str
    employment_type: str | None = None
    degree_requirement: str | None = None
    recruitment_batch: str | None = None
    graduation_cohort: str | None = None
    salary_raw: str | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    description_clean: str
    description_chunks: list[dict[str, Any]] | None = None
    published_at: datetime | None = None
    days_since_published: int | None = None
    is_potentially_stale: bool = False
    created_at: datetime
    updated_at: datetime
    sources: list[LinkedSourceItem] = Field(default_factory=list)
    apply_channels: ApplyChannels = Field(default_factory=ApplyChannels)
