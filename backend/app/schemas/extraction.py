"""Pydantic v2 extraction schemas with strict physical isolation.

CRITICAL RED LINE:
- Models prefixed with `LLM*` represent raw LLM structured outputs and MUST NEVER
  contain `is_verified`, `verification_status`, `verification_tier`, or offset fields.
- Models prefixed with `Verified*` are produced EXCLUSIVELY by the deterministic
  Python `EvidenceVerifier` after LLM inference completes.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RequirementType = Literal["mandatory", "preferred", "unknown"]
VerificationStatus = Literal["verified", "needs_review", "unverified"]
VerificationMethod = Literal[
    "exact_match",
    "normalized_match",
    "fuzzy_span_alignment",
    "not_found",
]


# =============================================================================
# 1. Raw LLM Output Contracts (NO verification fields allowed)
# =============================================================================


class LLMSkillItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_name: str = Field(..., min_length=1, description="Canonical or raw skill name")
    requirement_type: RequirementType = Field(
        ..., description="mandatory | preferred | unknown"
    )
    source_chunk_id: str = Field(..., min_length=1, description="Cited chunk_id e.g. c3")
    quote: str = Field(..., min_length=1, description="Verbatim contiguous substring from chunk")


class LLMStringEvidenceField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(..., min_length=1)
    source_chunk_id: str = Field(..., min_length=1)
    quote: str = Field(..., min_length=1)


class LLMIntEvidenceField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: int = Field(..., ge=0)
    source_chunk_id: str = Field(..., min_length=1)
    quote: str = Field(..., min_length=1)


class LLMHardRequirements(BaseModel):
    model_config = ConfigDict(extra="forbid")

    degree: LLMStringEvidenceField | None = None
    graduation_cohort: LLMStringEvidenceField | None = None
    min_internship_months: LLMIntEvidenceField | None = None


class LLMJDExtractionOutput(BaseModel):
    """Strict schema passed to external LLM structured output.

    Contains NO verification/offset fields by architectural mandate.
    """

    model_config = ConfigDict(extra="forbid")

    company_name: str | None = None
    city: str | None = None
    category: str | None = None
    recruitment_batch: str | None = None
    salary_raw: str | None = None
    skills: list[LLMSkillItem] = Field(default_factory=list)
    hard_requirements: LLMHardRequirements = Field(default_factory=LLMHardRequirements)


# =============================================================================
# 2. Deterministically Verified Output Contracts (Python EvidenceVerifier only)
# =============================================================================


class EvidenceVerification(BaseModel):
    status: VerificationStatus
    method: VerificationMethod
    tier: Literal[1, 2, 3] | None = None
    chunk_id: str | None = None
    # Half-open character interval [start_offset, end_offset) on original chunk["text"]
    start_offset: int | None = None
    end_offset: int | None = None
    matched_text: str | None = None
    similarity_score: float | None = None


class VerifiedSkillItem(BaseModel):
    skill_name: str
    requirement_type: RequirementType
    source_chunk_id: str
    quote: str
    evidence: EvidenceVerification


class VerifiedStringRequirement(BaseModel):
    raw_value: str
    # Active filter value: ONLY populated when evidence.status == "verified" (Tier 1/2).
    # Tier 3 ("needs_review") and "unverified" MUST keep effective_value = None.
    effective_value: str | None
    gate_status: Literal["verified", "unknown"] = "unknown"
    gate_value: str = "unknown"
    source_chunk_id: str
    quote: str
    evidence: EvidenceVerification


class VerifiedIntRequirement(BaseModel):
    raw_value: int
    effective_value: int | None
    gate_status: Literal["verified", "unknown"] = "unknown"
    gate_value: str = "unknown"
    source_chunk_id: str
    quote: str
    evidence: EvidenceVerification


class VerifiedHardRequirements(BaseModel):
    degree: VerifiedStringRequirement | None = None
    graduation_cohort: VerifiedStringRequirement | None = None
    min_internship_months: VerifiedIntRequirement | None = None


class VerifiedJDExtractionResult(BaseModel):
    company_name: str | None = None
    city: str | None = None
    category: str | None = None
    recruitment_batch: str | None = None
    salary_raw: str | None = None
    skills: list[VerifiedSkillItem] = Field(default_factory=list)
    hard_requirements: VerifiedHardRequirements = Field(
        default_factory=VerifiedHardRequirements
    )
    verified_count: int = 0
    needs_review_count: int = 0
    unverified_count: int = 0
    degraded_hard_requirements: list[str] = Field(default_factory=list)
    retry_history: list[dict[str, Any]] = Field(default_factory=list)
