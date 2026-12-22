"""Pydantic v2 contracts for POST /internal/ingest/jobs.

Enforces:
- Automatic UTC aware datetime normalization on all incoming timestamp fields.
- Fixed 1024-dimensional dense vector check (`BAAI/bge-m3` / `Pro/BAAI/bge-m3`).
- Strict structural validation of pre-cleaned, pre-chunked, pre-verified payloads
  produced by the External Stateless Worker (zero server-side LLM/cleaning/embedding).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from backend.app.schemas.extraction import RequirementType, VerificationStatus


def normalize_to_utc(dt: datetime) -> datetime:
    """Force any parsed datetime into a timezone-aware UTC datetime."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


UtcDatetime = Annotated[datetime, AfterValidator(normalize_to_utc)]


class IngestChunkItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1)


class IngestSkillItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw_skill_name: str = Field(..., min_length=1, max_length=128)
    canonical_skill_name: str | None = Field(default=None, max_length=128)
    requirement_type: RequirementType = "mandatory"
    evidence_quote: str | None = None
    chunk_id: str | None = Field(default=None, max_length=64)
    start_offset: int | None = Field(default=None, ge=0)
    end_offset: int | None = Field(default=None, ge=0)
    verification_status: VerificationStatus = "unverified"
    verification_tier: Literal[1, 2, 3] | None = None


class IngestEmbeddingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    embedding_type: str = Field(default="full", min_length=1, max_length=64)
    chunk_id: str = Field(default="full", min_length=1, max_length=64)
    chunk_text: str = Field(..., min_length=1)
    embedding_model: str = Field(default="BAAI/bge-m3", min_length=1, max_length=128)
    vector: list[float]

    @field_validator("vector")
    @classmethod
    def _check_vector_dim(cls, v: list[float]) -> list[float]:
        if len(v) != 1024:
            raise ValueError(f"Expected 1024-d embedding vector, got {len(v)}")
        return v


class IngestJobRecord(BaseModel):
    """Pre-processed job record pushed by External Stateless Worker."""

    model_config = ConfigDict(extra="forbid")

    # Raw source provenance
    source_platform: str = Field(..., min_length=1, max_length=64)
    source_channel: str = Field(..., min_length=1, max_length=64)
    external_job_id: str = Field(..., min_length=1, max_length=128)
    url: str = Field(..., min_length=1)
    url_hash: str = Field(..., min_length=8, max_length=64)
    raw_title: str = Field(..., min_length=1, max_length=512)
    raw_content: str
    raw_payload: dict[str, Any] | None = None
    content_hash: str = Field(..., min_length=8, max_length=64)
    published_at: UtcDatetime | None = None
    crawled_at: UtcDatetime

    # Normalized & pre-extracted Job fields
    title: str = Field(..., min_length=1, max_length=512)
    source_type: Literal["single_job", "campus_announcement"] = "single_job"
    extraction_status: Literal[
        "pending", "extracted", "failed", "skipped_no_text"
    ] = "extracted"
    company_name: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=128)
    category: str | None = Field(default=None, max_length=128)
    employment_type: str | None = Field(default=None, max_length=64)
    degree_requirement: str | None = Field(default=None, max_length=64)
    recruitment_batch: str | None = Field(default=None, max_length=64)
    graduation_cohort: str | None = Field(default=None, max_length=64)
    salary_raw: str | None = Field(default=None, max_length=128)
    salary_min: int | None = None
    salary_max: int | None = None
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)

    description_clean: str
    description_chunks: list[IngestChunkItem] = Field(default_factory=list)
    extracted_payload: dict[str, Any] | None = None
    skills: list[IngestSkillItem] = Field(default_factory=list)
    embeddings: list[IngestEmbeddingItem] = Field(default_factory=list)


class IngestCheckpointUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_name: str = Field(..., min_length=1, max_length=64)
    channel: str = Field(..., min_length=1, max_length=64)
    endpoint_url: str = Field(..., min_length=1)
    etag: str | None = Field(default=None, max_length=255)
    last_modified: str | None = Field(default=None, max_length=255)
    last_published_at: UtcDatetime | None = None
    last_status: str = Field(default="ingest_ok", max_length=64)


class IngestJobsBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jobs: list[IngestJobRecord] = Field(default_factory=list)
    checkpoint: IngestCheckpointUpdate | None = None


class IngestJobsBatchResponse(BaseModel):
    inserted: int
    updated: int
    unchanged: int
    embeddings_upserted: int
    checkpoint_updated: bool
    bm25_refreshed: bool
    bm25_index_version: str | None = None
