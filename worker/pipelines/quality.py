"""Deterministic Data Quality Score (Q) calculator.

Formula:
  Q = 0.3 * C + 0.3 * A + 0.2 * F + 0.2 * R   (clamped to [0.0, 1.0])

Where:
- C (Completeness): coverage of key structured fields + non-empty chunks & skills
- A (Verifiability Accuracy): ratio of EvidenceVerifier Tier 1/2 `verified` items
- F (Freshness): smooth exponential decay computed strictly on Asia/Shanghai
  calendar-day boundaries (`exp(-days_old / 30.0)`)
- R (Source Reliability): externalized weight from `config/source_weights.json`
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE_WEIGHTS_PATH = REPO_ROOT / "config" / "source_weights.json"
ASIA_SHANGHAI_TZ = timezone(timedelta(hours=8))


@dataclass(frozen=True, slots=True)
class QualityScoreBreakdown:
    completeness: float
    verifiability: float
    freshness: float
    reliability: float
    quality_score: float
    days_old_shanghai: int | None


def load_source_weights(
    path: Path = DEFAULT_SOURCE_WEIGHTS_PATH,
) -> tuple[float, dict[str, float]]:
    if not path.exists():
        return 0.65, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    default_w = float(data.get("default_weight", 0.65))
    raw_sources = data.get("sources") or {}
    sources = {str(k): float(v) for k, v in raw_sources.items()}
    return default_w, sources


def _to_shanghai(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ASIA_SHANGHAI_TZ)


def compute_freshness_shanghai(
    published_at: datetime | None,
    *,
    now: datetime | None = None,
    half_life_scale_days: float = 30.0,
) -> tuple[float, int | None]:
    """Compute smoothness freshness strictly using Asia/Shanghai calendar-day boundary."""
    if published_at is None:
        return 0.3, None
    now_utc = now or datetime.now(timezone.utc)
    pub_sh = _to_shanghai(published_at)
    now_sh = _to_shanghai(now_utc)
    days_old = max(0, (now_sh.date() - pub_sh.date()).days)
    score = math.exp(-days_old / half_life_scale_days)
    return round(max(0.0, min(1.0, score)), 4), days_old


def compute_quality_score(
    *,
    source_platform: str,
    title: str | None,
    company_name: str | None,
    city: str | None,
    category: str | None,
    salary_raw: str | None,
    degree_requirement: str | None,
    graduation_cohort: str | None,
    chunks: Sequence[Any],
    skills: Sequence[Any],
    extraction_status: str,
    verified_count: int = 0,
    needs_review_count: int = 0,
    unverified_count: int = 0,
    published_at: datetime | None = None,
    now: datetime | None = None,
    source_weights_path: Path = DEFAULT_SOURCE_WEIGHTS_PATH,
    is_structured_list: bool = False,
) -> QualityScoreBreakdown:
    # 1. C: Completeness (9 structured/content indicators)
    indicators = (
        bool(title and title.strip()),
        bool(company_name and company_name.strip()),
        bool(city and city.strip()),
        bool(category and category.strip()),
        bool(salary_raw and salary_raw.strip()),
        bool(degree_requirement and degree_requirement.strip()),
        bool(graduation_cohort and graduation_cohort.strip()),
        len(chunks) > 0,
        len(skills) > 0,
    )
    completeness = round(sum(1 for flag in indicators if flag) / len(indicators), 4)

    # 2. A: Verifiability accuracy
    total_evidence = verified_count + needs_review_count + unverified_count
    if extraction_status in ("skipped_no_text", "failed"):
        verifiability = 0.0
    elif total_evidence == 0:
        if is_structured_list and extraction_status == "extracted":
            # Structured official list API records (e.g. ncss_national) lack long prose JDs
            # but supply verifiable platform fields; avoid penalizing them down to 0.0.
            verifiability = round(max(0.55, min(0.80, 0.45 + 0.35 * completeness)), 4)
        else:
            verifiability = 0.0
    else:
        verifiability = round(
            max(0.0, min(1.0, verified_count / total_evidence)),
            4,
        )

    # 3. F: Freshness in Asia/Shanghai natural days
    freshness, days_old = compute_freshness_shanghai(published_at, now=now)

    # 4. R: Externalized source reliability weight
    default_w, weights_map = load_source_weights(source_weights_path)
    reliability = round(max(0.0, min(1.0, weights_map.get(source_platform, default_w))), 4)

    q_raw = (
        0.3 * completeness
        + 0.3 * verifiability
        + 0.2 * freshness
        + 0.2 * reliability
    )
    q_final = round(max(0.0, min(1.0, q_raw)), 4)

    return QualityScoreBreakdown(
        completeness=completeness,
        verifiability=verifiability,
        freshness=freshness,
        reliability=reliability,
        quality_score=q_final,
        days_old_shanghai=days_old,
    )


def is_quality_acceptable(
    *,
    title: str | None,
    url: str | None,
    company_name: str | None,
    description_chunks: Sequence[Any],
    extraction_status: str,
    quality_score: float,
    is_structured_list: bool = False,
) -> tuple[bool, str]:
    """Deterministic quality gate deciding whether a record counts as an effective active job."""
    if not title or not title.strip():
        return False, "empty_title"
    if not url or not url.strip():
        return False, "missing_source_url"
    if extraction_status == "skipped_no_text" or len(description_chunks) == 0:
        return False, "skipped_no_text"
    if is_structured_list:
        if not company_name or not company_name.strip():
            return False, "structured_missing_company"
        return True, "ok_structured_list"
    if quality_score < 0.25:
        return False, "quality_score_too_low"
    return True, "ok"
