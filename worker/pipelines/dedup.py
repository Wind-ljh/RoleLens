"""Multi-stage cross-source deduplicator with hard distinguishing-key guards.

Red Line:
- Cross-source aggregation MUST NEVER merge jobs that differ on any non-null
  hard distinguishing key: `city`, `graduation_cohort`, or `recruitment_batch`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from rapidfuzz import fuzz

DedupVerdict = Literal["duplicate", "new_job", "needs_review"]

_COMPANY_CORP_RE = re.compile(
    r"(?:股份有限公司|有限责任公司|有限公司|集团有限公司|集团)$"
)
_COMPANY_INDUSTRY_TAIL_RE = re.compile(
    r"(?:信息技术|网络科技|科技|信息|网络|技术|软件)$"
)


def normalize_company_name(name: str | None) -> str:
    if not name:
        return ""
    cleaned = re.sub(r"[\s()（）·\-_,，.。]+", "", name.strip().lower())
    # Strip trailing corporate legal suffixes iteratively
    while True:
        updated = _COMPANY_CORP_RE.sub("", cleaned)
        if updated == cleaned:
            break
        cleaned = updated
    # Strip common generic industry tail only when at least 2 core chars remain
    stripped_tail = _COMPANY_INDUSTRY_TAIL_RE.sub("", cleaned)
    if len(stripped_tail) >= 2:
        cleaned = stripped_tail
    return cleaned or re.sub(r"\s+", "", name.strip().lower())


def normalize_city(city: str | None) -> str:
    if not city:
        return ""
    cleaned = re.sub(r"[\s,，/|-]+", "", city.strip().lower())
    if cleaned.endswith("市") and len(cleaned) > 1:
        cleaned = cleaned[:-1]
    return cleaned


def normalize_cohort(cohort: str | None) -> str:
    if not cohort:
        return ""
    raw = cohort.strip().lower()
    m = re.search(r"(20\d{2})", raw)
    if m:
        return m.group(1)
    m2 = re.search(r"(\d{2})\s*届", raw)
    if m2:
        return f"20{m2.group(1)}"
    return re.sub(r"\s+", "", raw)


def normalize_recruitment_batch(batch: str | None) -> str:
    if not batch:
        return ""
    raw = batch.strip().lower()
    if any(k in raw for k in ("暑期", "summer")):
        return "summer_intern"
    if any(k in raw for k in ("日常", "daily")):
        return "daily_intern"
    if any(k in raw for k in ("实习", "intern")):
        return "intern"
    if any(k in raw for k in ("秋", "autumn", "fall")):
        return "autumn"
    if any(k in raw for k in ("春", "spring")):
        return "spring"
    return re.sub(r"\s+", "", raw)


@dataclass(frozen=True, slots=True)
class DedupCandidate:
    job_id: str
    source_platform: str
    external_job_id: str
    url_hash: str
    title: str
    company_name: str | None = None
    city: str | None = None
    graduation_cohort: str | None = None
    recruitment_batch: str | None = None
    skills: tuple[str, ...] = field(default_factory=tuple)
    embedding: tuple[float, ...] | None = None


@dataclass(frozen=True, slots=True)
class DedupDecision:
    verdict: DedupVerdict
    matched_job_id: str | None
    reason: str
    company_similarity: float
    title_similarity: float
    skill_jaccard: float
    semantic_similarity: float | None
    composite_score: float


def _skill_jaccard(a: Sequence[str], b: Sequence[str]) -> float:
    sa = {s.strip().lower() for s in a if s and s.strip()}
    sb = {s.strip().lower() for s in b if s and s.strip()}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _cosine_sim(a: Sequence[float] | None, b: Sequence[float] | None) -> float | None:
    if a is None or b is None:
        return None
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    if va.shape != vb.shape or va.size == 0:
        return None
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na == 0.0 or nb == 0.0:
        return None
    sim = float(np.dot(va, vb) / (na * nb))
    return max(0.0, min(1.0, sim))


def _check_hard_keys(
    incoming: DedupCandidate,
    existing: DedupCandidate,
) -> str | None:
    """Return `hard_key_mismatch:<field>` if any shared non-null hard key differs."""
    checks = (
        ("city", normalize_city(incoming.city), normalize_city(existing.city)),
        (
            "graduation_cohort",
            normalize_cohort(incoming.graduation_cohort),
            normalize_cohort(existing.graduation_cohort),
        ),
        (
            "recruitment_batch",
            normalize_recruitment_batch(incoming.recruitment_batch),
            normalize_recruitment_batch(existing.recruitment_batch),
        ),
    )
    for field_name, val_in, val_ex in checks:
        if val_in and val_ex and val_in != val_ex:
            return f"hard_key_mismatch:{field_name}"
    return None


class MultiStageDeduplicator:
    """Evaluates incoming postings against existing candidates across 3 deterministic stages."""

    def __init__(
        self,
        *,
        company_threshold: float = 85.0,
        duplicate_threshold: float = 0.85,
        review_threshold: float = 0.68,
    ) -> None:
        self.company_threshold = company_threshold
        self.duplicate_threshold = duplicate_threshold
        self.review_threshold = review_threshold

    def evaluate(
        self,
        incoming: DedupCandidate,
        existing_candidates: Sequence[DedupCandidate],
    ) -> DedupDecision:
        if not existing_candidates:
            return DedupDecision(
                verdict="new_job",
                matched_job_id=None,
                reason="no_existing_candidates",
                company_similarity=0.0,
                title_similarity=0.0,
                skill_jaccard=0.0,
                semantic_similarity=None,
                composite_score=0.0,
            )

        # Stage 1: Exact source provenance match
        for cand in existing_candidates:
            same_ext = (
                cand.source_platform == incoming.source_platform
                and cand.external_job_id == incoming.external_job_id
            )
            same_url = bool(incoming.url_hash and cand.url_hash == incoming.url_hash)
            if same_ext or same_url:
                return DedupDecision(
                    verdict="duplicate",
                    matched_job_id=cand.job_id,
                    reason="exact_source_or_url_match",
                    company_similarity=1.0,
                    title_similarity=1.0,
                    skill_jaccard=1.0,
                    semantic_similarity=1.0 if incoming.embedding and cand.embedding else None,
                    composite_score=1.0,
                )

        # Stage 2 & 3: Hard distinguishing keys guard + Multi-signal similarity
        in_comp = normalize_company_name(incoming.company_name)
        best_decision: DedupDecision | None = None
        last_hard_mismatch: str | None = None

        for cand in existing_candidates:
            mismatch = _check_hard_keys(incoming, cand)
            if mismatch is not None:
                last_hard_mismatch = mismatch
                continue

            cand_comp = normalize_company_name(cand.company_name)
            if not in_comp or not cand_comp:
                continue

            if in_comp == cand_comp:
                comp_sim_pct = 100.0
            else:
                comp_sim_pct = float(fuzz.ratio(in_comp, cand_comp))
            if comp_sim_pct < self.company_threshold:
                continue

            comp_sim = comp_sim_pct / 100.0
            title_sim = (
                float(
                    fuzz.token_set_ratio(
                        incoming.title.strip().lower(),
                        cand.title.strip().lower(),
                    )
                )
                / 100.0
            )
            sk_jaccard = _skill_jaccard(incoming.skills, cand.skills)
            sem_sim = _cosine_sim(incoming.embedding, cand.embedding)

            if sem_sim is not None:
                composite = (
                    0.35 * comp_sim + 0.35 * title_sim + 0.15 * sk_jaccard + 0.15 * sem_sim
                )
            else:
                # Re-normalize weights when optional dense vectors are omitted
                if incoming.skills and cand.skills:
                    composite = 0.40 * comp_sim + 0.45 * title_sim + 0.15 * sk_jaccard
                else:
                    composite = 0.45 * comp_sim + 0.55 * title_sim

            composite = round(min(1.0, max(0.0, composite)), 4)
            if best_decision is None or composite > best_decision.composite_score:
                if composite >= self.duplicate_threshold:
                    verdict: DedupVerdict = "duplicate"
                    reason = "cross_source_high_confidence_match"
                elif composite >= self.review_threshold:
                    verdict = "needs_review"
                    reason = "cross_source_partial_match"
                else:
                    verdict = "new_job"
                    reason = "similarity_below_threshold"

                best_decision = DedupDecision(
                    verdict=verdict,
                    matched_job_id=cand.job_id if verdict != "new_job" else None,
                    reason=reason,
                    company_similarity=round(comp_sim, 4),
                    title_similarity=round(title_sim, 4),
                    skill_jaccard=round(sk_jaccard, 4),
                    semantic_similarity=round(sem_sim, 4) if sem_sim is not None else None,
                    composite_score=composite,
                )

        if best_decision is not None:
            return best_decision

        return DedupDecision(
            verdict="new_job",
            matched_job_id=None,
            reason=last_hard_mismatch or "distinct_company_or_insufficient_overlap",
            company_similarity=0.0,
            title_similarity=0.0,
            skill_jaccard=0.0,
            semantic_similarity=None,
            composite_score=0.0,
        )
