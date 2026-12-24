"""Four-stage recommendation engine: SQL Filter -> Hybrid RRF -> BGE-Reranker -> Score & Gate."""

from __future__ import annotations

import asyncio
import json
import math
import re
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import get_settings
from backend.app.models.job import Job, JobEmbedding, JobSource, JobSourceLink
from backend.app.models.recommendation import RecommendationImpression
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.skill import JobSkill
from backend.app.models.user import UserProfile
from backend.app.schemas.recommendation import (
    AnnotatedJdChunk,
    EvidenceHighlightSpan,
    GateCheckItem,
    GateStatus,
    MatchedResumeChunk,
    MatchEvidenceDetail,
    RecommendationItem,
    RecommendationRequest,
    RecommendationResponse,
    RecommendationTiming,
    ScoreBreakdown,
)
from backend.app.services.apply_channels import extract_apply_channels
from backend.app.services.freshness import (
    compute_staleness_fields,
    effective_published_at_expr,
    utc_cutoff_for_days,
)
from backend.app.services.pii_sanitizer import (
    DEFAULT_TAXONOMY_PATH,
    build_outbound_resume_text,
    extract_resume_skills,
    load_skill_alias_map,
    sanitize_resume_chunks,
)
from backend.app.services.rec_cache import (
    BoundedTTLCache,
    CachedRecommendationPool,
    compute_profile_fingerprint,
    compute_resume_content_hash,
    get_job_domains_cache,
    get_job_inferred_skills_cache,
    get_query_vector_cache,
    get_rec_result_cache,
    get_rec_single_flight,
)
from backend.app.services.reranker import (
    RerankerProvider,
    SafeReranker,
    build_compact_reranker_doc,
)
from backend.app.services.retriever import (
    BM25IndexManager,
    BM25JobIndex,
    DEFAULT_BM25_CACHE_DIR,
    EmbeddingProvider,
    RankedDoc,
    TechAwareTokenizer,
    embed_single_text,
    reciprocal_rank_fusion,
)
from worker.pipelines.dedup import normalize_city, normalize_cohort

SCORING_MODEL_VERSION = "3.0.0"

# Plain projections only: scoring threads must never touch an ORM instance or session.
@dataclass(slots=True)
class _ScoringSkill:
    raw_skill_name: str
    requirement_type: str | None
    is_required: bool


@dataclass(slots=True)
class _ScoringJob:
    id: uuid.UUID
    title: str
    company_name: str | None
    city: str | None
    category: str | None
    salary_raw: str | None
    salary_min: int | None
    salary_max: int | None
    degree_requirement: str | None
    graduation_cohort: str | None
    updated_at: datetime
    published_at: datetime | None
    description_clean: str
    hard_requirements: dict[str, Any] | None
    job_skills: list[_ScoringSkill] = field(default_factory=list)
    source_platforms: list[str] = field(default_factory=list)
    description_chunks: list[dict[str, Any]] | None = None


@dataclass(slots=True)
class _ScoringUser:
    education_level: str | None
    graduation_cohort: str | None
    available_months: int | None
    expected_salary_min: int | None
    target_cities: list[str]
    target_categories: list[str]


@dataclass(slots=True)
class _ScoringResume:
    major: str | None
    graduation_cohort: str | None
    parsed_profile: dict[str, Any]
    outbound_text: str
    tokens: set[str] | None = None


@dataclass(frozen=True, slots=True)
class _FallbackPool(CachedRecommendationPool):
    # Keep the same cache key, eviction bound and explicit invalidation as healthy pools.
    retry_at: float = field(default_factory=lambda: time.monotonic() + 10.0)


_JobInput = Job | _ScoringJob
_UserInput = UserProfile | _ScoringUser
_ResumeInput = Resume | _ScoringResume
_JOB_TOKENS = BoundedTTLCache[tuple[set[str], set[str]]](maxsize=2500, ttl_seconds=1800)
_TAXONOMY_LOCK = threading.Lock()
_SHARED_TOKENIZER: TechAwareTokenizer | None = None
_TAXONOMY_CACHE_MTIME: float | None = None
_TAXONOMY_LAST_CHECK_MONO: float = 0.0
_TAXONOMY_STAT_TTL_SECONDS: float = 5.0
_CATEGORY_KEYWORDS_CACHE: list[dict[str, Any]] = []
_SKILL_DOMAIN_MAP: dict[str, str] = {}
_DOMAIN_ADJACENCY_MAP: dict[str, set[str]] = {}
_CATEGORY_ALIAS_TO_DOMAIN: dict[str, str] = {}
_CATEGORY_CODE_TO_ALIASES: dict[str, list[str]] = {}

_GENERIC_BOILERPLATE_TOKENS: frozenset[str] = frozenset(
    {
        "项目", "经验", "经历", "负责", "参与", "团队", "能力", "工作", "学习",
        "优秀", "良好", "熟悉", "掌握", "精通", "了解", "具备", "具有", "相关",
        "专业", "本科", "硕士", "博士", "学历", "岗位", "职位", "职责", "要求",
        "优先", "任职", "公司", "企业", "单位", "管理", "推进", "完成", "支持",
        "组织", "活动", "学生", "学校", "校园", "招聘", "诚聘", "公告", "实习",
        "实习生", "校招", "应届", "应届生", "毕业生", "老师", "人员", "方向",
        "以上", "以下", "能够", "以及", "通过", "进行", "提供", "平台", "业务",
        "系统", "方案", "沟通", "协作", "精神", "责任心", "抗压", "解决", "问题",
        "分析", "日常", "协助", "配合", "执行", "落地", "建设", "持续", "提升",
    }
)


def _ensure_taxonomy_cache() -> TechAwareTokenizer:
    with _TAXONOMY_LOCK:
        return _refresh_taxonomy_cache()


def _refresh_taxonomy_cache() -> TechAwareTokenizer:
    global _SHARED_TOKENIZER, _TAXONOMY_CACHE_MTIME, _TAXONOMY_LAST_CHECK_MONO
    global _CATEGORY_KEYWORDS_CACHE, _SKILL_DOMAIN_MAP, _DOMAIN_ADJACENCY_MAP
    global _CATEGORY_ALIAS_TO_DOMAIN, _CATEGORY_CODE_TO_ALIASES
    now_mono = time.monotonic()
    if (
        _SHARED_TOKENIZER is not None
        and (now_mono - _TAXONOMY_LAST_CHECK_MONO) < _TAXONOMY_STAT_TTL_SECONDS
    ):
        return _SHARED_TOKENIZER
    _TAXONOMY_LAST_CHECK_MONO = now_mono
    mtime = DEFAULT_TAXONOMY_PATH.stat().st_mtime if DEFAULT_TAXONOMY_PATH.exists() else None
    if _SHARED_TOKENIZER is None or mtime != _TAXONOMY_CACHE_MTIME:
        _SHARED_TOKENIZER = TechAwareTokenizer()
        _TAXONOMY_CACHE_MTIME = mtime
        if DEFAULT_TAXONOMY_PATH.exists():
            data = json.loads(DEFAULT_TAXONOMY_PATH.read_text(encoding="utf-8"))
            cats = list(data.get("categories") or [])
            _CATEGORY_KEYWORDS_CACHE = cats

            alias_to_dom: dict[str, str] = {}
            code_to_aliases: dict[str, list[str]] = {}
            for cat in cats:
                code = str(cat.get("code") or "").strip().lower()
                label = str(cat.get("label") or "").strip().lower()
                dom = str(cat.get("domain") or code).strip().lower()
                if not code:
                    continue
                all_names = [code]
                alias_to_dom[code] = dom
                if label:
                    alias_to_dom[label] = dom
                for a in cat.get("aliases") or []:
                    a_low = str(a).strip().lower()
                    if a_low:
                        alias_to_dom[a_low] = dom
                        all_names.append(a_low)
                code_to_aliases[code] = list(dict.fromkeys(all_names))
            _CATEGORY_ALIAS_TO_DOMAIN = alias_to_dom
            _CATEGORY_CODE_TO_ALIASES = code_to_aliases

            sk_dom: dict[str, str] = {}
            for sk in data.get("skills") or []:
                canon = str(sk.get("canonical") or "").strip().lower()
                dom = str(sk.get("domain") or "").strip().lower()
                if canon and dom:
                    sk_dom[canon] = dom
                for a in sk.get("aliases") or []:
                    a_low = str(a).strip().lower()
                    if a_low and dom:
                        sk_dom[a_low] = dom
            _SKILL_DOMAIN_MAP = sk_dom

            adj_raw = data.get("domain_adjacency") or {}
            adj_map: dict[str, set[str]] = {}
            for k, vals in adj_raw.items():
                k_low = str(k).strip().lower()
                adj_map.setdefault(k_low, set())
                for v in vals or []:
                    v_low = str(v).strip().lower()
                    if v_low:
                        adj_map[k_low].add(v_low)
                        adj_map.setdefault(v_low, set()).add(k_low)
            _DOMAIN_ADJACENCY_MAP = adj_map
        else:
            _CATEGORY_KEYWORDS_CACHE = []
            _SKILL_DOMAIN_MAP = {}
            _DOMAIN_ADJACENCY_MAP = {}
            _CATEGORY_ALIAS_TO_DOMAIN = {}
            _CATEGORY_CODE_TO_ALIASES = {}
    return _SHARED_TOKENIZER


def _get_shared_tokenizer() -> TechAwareTokenizer:
    return _ensure_taxonomy_cache()


def expand_category_filter(category_input: str) -> list[str]:
    """Expand a category code/label into itself plus legacy DB aliases."""
    _ensure_taxonomy_cache()
    raw = category_input.strip().lower()
    if not raw:
        return []
    dom = _CATEGORY_ALIAS_TO_DOMAIN.get(raw)
    if dom and dom in _CATEGORY_CODE_TO_ALIASES:
        return _CATEGORY_CODE_TO_ALIASES[dom]
    if raw in _CATEGORY_CODE_TO_ALIASES:
        return _CATEGORY_CODE_TO_ALIASES[raw]
    return [category_input.strip()]


def _map_text_to_domain(text: str | None) -> str | None:
    if not text:
        return None
    _ensure_taxonomy_cache()
    low = text.strip().lower()
    if not low:
        return None
    if low in _CATEGORY_ALIAS_TO_DOMAIN:
        return _CATEGORY_ALIAS_TO_DOMAIN[low]
    for cat in _CATEGORY_KEYWORDS_CACHE:
        dom = str(cat.get("domain") or cat.get("code") or "").strip().lower()
        if not dom or dom == "general_management":
            continue
        label = str(cat.get("label") or "").strip().lower()
        if label and (label in low or low in label):
            return dom
        for mk in cat.get("major_keywords") or []:
            mk_low = str(mk).strip().lower()
            if mk_low and mk_low in low:
                return dom
        for kw in cat.get("keywords") or []:
            kw_low = str(kw).strip().lower()
            if kw_low and kw_low in low:
                return dom
    return None


def _resume_outbound(resume: _ResumeInput) -> str:
    if isinstance(resume, _ScoringResume):
        return resume.outbound_text
    return build_outbound_resume_text(resume.resume_chunks or [])


def _infer_user_domains(
    user: _UserInput,
    resume: _ResumeInput,
    user_skills_lower: set[str],
) -> dict[str, float]:
    """Symmetrically infer user's target/background domains across all 10 major directions."""
    _ensure_taxonomy_cache()
    weights: dict[str, float] = {}

    def _add(dom: str | None, pts: float) -> None:
        if not dom or pts <= 0:
            return
        weights[dom] = weights.get(dom, 0.0) + pts

    # 1. Explicit target categories
    for tc in user.target_categories or []:
        _add(_map_text_to_domain(str(tc)), 3.0)

    # 2. Resume major field
    if resume.major:
        major_low = resume.major.strip().lower()
        for cat in _CATEGORY_KEYWORDS_CACHE:
            dom = str(cat.get("domain") or cat.get("code") or "").strip().lower()
            if not dom or dom == "general_management":
                continue
            if any(str(mk).lower() in major_low for mk in (cat.get("major_keywords") or []) if mk):
                _add(dom, 3.0)

    # 3. Specific domain skill votes (ignore universal general_management skills like Office/CET-6)
    for sk in user_skills_lower:
        dom = _SKILL_DOMAIN_MAP.get(sk)
        if dom and dom != "general_management":
            _add(dom, 1.2)

    # 4. Light keyword fallback on outbound resume text when explicit signals are sparse
    if not any(d != "general_management" for d in weights):
        resume_text = _resume_outbound(resume)[:1200].lower()
        if resume_text:
            for cat in _CATEGORY_KEYWORDS_CACHE:
                dom = str(cat.get("domain") or cat.get("code") or "").strip().lower()
                if not dom or dom == "general_management":
                    continue
                hits = sum(
                    1
                    for kw in (cat.get("keywords") or [])
                    if str(kw).strip().lower() in resume_text
                )
                if hits > 0:
                    _add(dom, min(2.4, hits * 0.8))

    return weights


def _job_static_cache_key(job: _JobInput) -> tuple[str, str, float | None] | None:
    if job.id is None:
        return None
    upd = job.updated_at.isoformat() if job.updated_at is not None else "none"
    return (str(job.id), upd, _TAXONOMY_CACHE_MTIME)


def _infer_job_domains(
    job: _JobInput,
    job_skills: Sequence[JobSkill | _ScoringSkill],
) -> dict[str, float]:
    """Symmetrically infer a job's domain(s) from category, title, skills, and description."""
    _ensure_taxonomy_cache()
    cache_key = _job_static_cache_key(job)
    dom_cache = get_job_domains_cache()
    if cache_key is not None:
        cached = dom_cache.get(cache_key)
        if cached is not None:
            return cached
    weights: dict[str, float] = {}

    def _add(dom: str | None, pts: float) -> None:
        if not dom or pts <= 0:
            return
        weights[dom] = weights.get(dom, 0.0) + pts

    # 1. Stored normalized category (handles legacy CS aliases via taxonomy)
    if job.category:
        cat_dom = _CATEGORY_ALIAS_TO_DOMAIN.get(job.category.strip().lower())
        if cat_dom:
            _add(cat_dom, 0.6 if cat_dom == "general_management" else 3.0)

    # 2. Extracted job skills
    for jsk in job_skills:
        sk_dom = _SKILL_DOMAIN_MAP.get((jsk.raw_skill_name or "").strip().lower())
        if sk_dom and sk_dom != "general_management":
            _add(sk_dom, 1.2)

    # 3. Title & leading description keyword matches
    title_low = (job.title or "").strip().lower()
    desc_low = (job.description_clean or "")[:600].lower()
    for cat in _CATEGORY_KEYWORDS_CACHE:
        dom = str(cat.get("domain") or cat.get("code") or "").strip().lower()
        if not dom:
            continue
        is_gen = dom == "general_management"
        title_hit = False
        for kw in cat.get("keywords") or []:
            kw_low = str(kw).strip().lower()
            if not kw_low:
                continue
            if kw_low in title_low:
                _add(dom, 0.6 if is_gen else 2.5)
                title_hit = True
                break
        if not is_gen and not title_hit and desc_low:
            body_hits = sum(
                1
                for kw in (cat.get("keywords") or [])
                if str(kw).strip().lower() in desc_low
            )
            if body_hits > 0:
                _add(dom, min(2.4, body_hits * 0.6))

    if cache_key is not None:
        dom_cache.set(cache_key, weights)
    return weights


def _top_specific_domains(weights: dict[str, float]) -> set[str]:
    specific = {
        dom: w for dom, w in weights.items() if dom != "general_management" and w >= 1.2
    }
    if not specific:
        return set()
    max_w = max(specific.values())
    threshold = max(1.2, max_w * 0.55)
    return {dom for dom, w in specific.items() if w >= threshold}


def _evaluate_domain_alignment(
    user_domains: dict[str, float],
    job_domains: dict[str, float],
) -> tuple[str, float, float]:
    """Return `(relation, max_user_strength, max_job_strength)`.

    Relations (fully symmetric across all 10 major domains):
    - `"same"`: user & job primary specific domains overlap
    - `"adjacent"`: domains are neighbors in `domain_adjacency`
    - `"general"`: job is explicitly general campus/management with no narrow domain
    - `"cross"`: both sides have clear, disjoint, non-adjacent specific domains
    - `"unknown"`: insufficient signal on either side
    """
    _ensure_taxonomy_cache()
    u_top = _top_specific_domains(user_domains)
    j_top = _top_specific_domains(job_domains)
    u_max = max((user_domains[d] for d in u_top), default=0.0)
    j_max = max((job_domains[d] for d in j_top), default=0.0)

    if not u_top:
        return "unknown", 0.0, j_max
    if not j_top:
        if job_domains.get("general_management", 0.0) > 0:
            return "general", u_max, 0.0
        return "unknown", u_max, 0.0

    if u_top & j_top:
        return "same", u_max, j_max
    for u_dom in u_top:
        neighbors = _DOMAIN_ADJACENCY_MAP.get(u_dom, set())
        if neighbors & j_top:
            return "adjacent", u_max, j_max
    return "cross", u_max, j_max


def _calibrate_embedding_cosine(raw_cos: float, model_name: str = "") -> float:
    """De-bias anisotropic dense cosine similarity calibrated per model family."""
    if raw_cos >= 0.96:
        return round(min(1.0, raw_cos), 4)
    is_qwen3 = "qwen3-embedding" in (model_name or "").lower()
    if is_qwen3:
        # Calibrated from Round 2 eval on 365 jobs (pos mean=0.520, neg mean=0.431)
        if raw_cos <= 0.25:
            return round(max(0.05, raw_cos * 0.45), 4)
        mapped = 0.12 + (raw_cos - 0.25) / (0.72 - 0.25) * (0.95 - 0.12)
        return round(max(0.05, min(1.0, mapped)), 4)
    # Default BGE-M3 piecewise linear map: [0.32, 0.86] -> [0.112, 0.95]
    if raw_cos <= 0.32:
        return round(max(0.05, raw_cos * 0.35), 4)
    mapped = 0.112 + (raw_cos - 0.32) / (0.86 - 0.32) * (0.95 - 0.112)
    return round(max(0.05, min(1.0, mapped)), 4)


def _is_postgres_session(db: AsyncSession) -> bool:
    """Safely detect whether an AsyncSession (or offline test adapter) targets PostgreSQL."""
    try:
        bind = db.get_bind()
        return bind.dialect.name == "postgresql"
    except Exception:  # noqa: BLE001
        sync_s = getattr(db, "_sync", None)
        if sync_s is not None:
            try:
                return sync_s.get_bind().dialect.name == "postgresql"
            except Exception:  # noqa: BLE001
                return False
        return False


def _meaningful_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for token in _get_shared_tokenizer().tokenize(text):
        low = token.lower().strip()
        if not low or low in _GENERIC_BOILERPLATE_TOKENS:
            continue
        if len(low) >= 2 or (low.isascii() and low.isalpha()):
            tokens.add(low)
    return tokens


def _resume_tokens(resume: _ResumeInput) -> set[str] | None:
    parts = [_resume_outbound(resume)]
    skills = (resume.parsed_profile or {}).get("extracted_skills") or []
    if isinstance(skills, list) and skills:
        parts.append(" ".join(str(s) for s in skills if s))
    text = "\n".join(parts).strip()
    # A missing document and a document containing only boilerplate score differently.
    return _meaningful_tokens(text) if text else None


def _compute_semantic_score(
    job: _JobInput,
    resume: _ResumeInput,
    *,
    query_vec: np.ndarray | None = None,
    precomputed_cosine: float | None = None,
    skip_orm_embeddings: bool = False,
    user_skills_lower: set[str] | None = None,
    domain_relation: str = "unknown",
    active_embedding_model: str | None = None,
) -> float:
    """Deterministic single-source semantic & domain similarity score in [0.0, 1.0]."""
    target_model = active_embedding_model or ""

    if precomputed_cosine is not None and precomputed_cosine > 0.0:
        return _calibrate_embedding_cosine(precomputed_cosine, model_name=target_model)

    if not skip_orm_embeddings and isinstance(job, Job) and isinstance(resume, Resume):
        q_vec = query_vec
        if q_vec is None:
            r_embs = list(resume.embeddings or [])
            if target_model:
                r_embs = [e for e in r_embs if getattr(e, "model_name", None) == target_model]
            resume_emb = next(iter(r_embs), None)
            if resume_emb is not None:
                q_vec = _parse_vector(resume_emb.embedding)
                if not target_model:
                    target_model = str(getattr(resume_emb, "model_name", "") or "")
        if q_vec is not None and (job.embeddings or []):
            j_embs = list(job.embeddings or [])
            if target_model:
                j_embs = [e for e in j_embs if getattr(e, "model_name", None) == target_model]
            sims = [
                _cosine_similarity(q_vec, _parse_vector(e.embedding))
                for e in j_embs
            ]
            if sims:
                return _calibrate_embedding_cosine(max(sims), model_name=target_model)

    r_set = resume.tokens if isinstance(resume, _ScoringResume) else _resume_tokens(resume)
    if r_set is None:
        return 0.25

    # Include text identity too: edits in the same timestamp tick must not reuse old tokens.
    key = (_job_static_cache_key(job), hash(job.title), hash(job.description_clean))
    cached = _JOB_TOKENS.get(key) if job.id is not None else None
    if cached is None:
        title = (job.title or "").strip()
        text = f"{title}\n{job.description_clean or ''}".strip()
        if not text:
            return 0.25
        j_set = _meaningful_tokens(text)
        t_set = _meaningful_tokens(title) if title != text else j_set
        if job.id is not None and len(j_set) <= 512:
            _JOB_TOKENS.set(key, (j_set, t_set))
    else:
        j_set, t_set = cached
    if not r_set or not j_set:
        return 0.22

    overlap_tokens = r_set & j_set
    overlap = len(overlap_tokens)
    title_overlap = len(r_set & t_set)

    denom_cov = max(4, min(len(r_set), len(j_set), 18))
    coverage = min(1.0, overlap / denom_cov)
    jaccard = overlap / max(1, len(r_set) + len(j_set) - overlap)
    title_bonus = min(0.18, title_overlap * 0.09)

    # Symmetric role bonus: awarded whenever user & job share the same major domain
    del user_skills_lower
    if domain_relation == "same":
        role_bonus = 0.14
    elif domain_relation == "adjacent":
        role_bonus = 0.05
    else:
        role_bonus = 0.0

    blended = 0.12 + 0.72 * (0.72 * coverage + 0.28 * jaccard) + title_bonus + role_bonus
    return round(max(0.10, min(0.95, blended)), 4)


def _resolve_cross_domain_cap(
    *,
    domain_relation: str,
    user_domain_strength: float,
    job_domain_strength: float,
    matched_specific_skills_count: int,
) -> float | None:
    """Symmetric cross-domain cap across ALL 10 major directions.

    Only applies when BOTH user and job have clear, disjoint, non-adjacent domains
    and 0 domain-specific skill hits. NEVER caps same/adjacent/general/unknown roles.
    """
    if matched_specific_skills_count > 0:
        return None
    if domain_relation != "cross":
        return None
    if user_domain_strength >= 2.5 and job_domain_strength >= 2.5:
        return 0.26
    return 0.34


def compute_job_match_breakdown(
    *,
    job: _JobInput,
    resume: _ResumeInput,
    user: _UserInput,
    query_vec: np.ndarray | None = None,
    precomputed_cosine: float | None = None,
    user_skills_lower: set[str] | None = None,
    user_domains: dict[str, float] | None = None,
    target_cities_norm: list[str] | None = None,
    target_cat_pairs: list[tuple[str, str | None]] | None = None,
    skip_orm_embeddings: bool = False,
    active_embedding_model: str | None = None,
) -> tuple[ScoreBreakdown, list[str], list[str], list[str]]:
    """Single source of truth for symmetric all-major job-resume match score."""
    _ensure_taxonomy_cache()
    eff_user_skills = (
        user_skills_lower if user_skills_lower is not None else _extract_user_skill_set(resume)
    )
    eff_user_domains = (
        user_domains
        if user_domains is not None
        else _infer_user_domains(user, resume, eff_user_skills)
    )
    job_domains = _infer_job_domains(job, job.job_skills or [])
    domain_relation, u_strength, j_strength = _evaluate_domain_alignment(
        eff_user_domains, job_domains
    )

    s_sem = _compute_semantic_score(
        job,
        resume,
        query_vec=query_vec,
        precomputed_cosine=precomputed_cosine,
        skip_orm_embeddings=skip_orm_embeddings,
        user_skills_lower=eff_user_skills,
        domain_relation=domain_relation,
        active_embedding_model=active_embedding_model,
    )
    s_skill, matched_sk, miss_req, miss_pref = _compute_skill_match(
        job, eff_user_skills, domain_relation=domain_relation
    )
    s_pref = _compute_preference_score(
        job,
        user,
        user_skills_lower=eff_user_skills,
        domain_relation=domain_relation,
        target_cities_norm=target_cities_norm,
        target_cat_pairs=target_cat_pairs,
    )

    raw_total = 0.45 * s_sem + 0.35 * s_skill + 0.20 * s_pref

    # Only count domain-specific skill hits (not universal Office/CET-6) to lift a cross-domain cap
    specific_matched = [
        sk
        for sk in matched_sk
        if _SKILL_DOMAIN_MAP.get(sk.strip().lower(), "general_management")
        != "general_management"
    ]
    cap = _resolve_cross_domain_cap(
        domain_relation=domain_relation,
        user_domain_strength=u_strength,
        job_domain_strength=j_strength,
        matched_specific_skills_count=len(specific_matched),
    )
    if cap is not None and raw_total > 1e-6 and (raw_total > cap or raw_total < 0.16):
        clamped_target = (
            max(0.16, min(cap, 0.18 + (cap - 0.18) * min(1.0, raw_total)))
            if raw_total > cap
            else 0.18
        )
        factor = clamped_target / raw_total
        s_sem = round(max(0.0, min(1.0, s_sem * factor)), 4)
        s_skill = round(max(0.0, min(1.0, s_skill * factor)), 4)
        s_pref = round(max(0.0, min(1.0, s_pref * factor)), 4)

    match_score = round(
        max(0.0, min(1.0, 0.45 * s_sem + 0.35 * s_skill + 0.20 * s_pref)),
        4,
    )
    breakdown = ScoreBreakdown(
        match_score=match_score,
        s_semantic=s_sem,
        s_skill=s_skill,
        s_preference=s_pref,
    )
    return breakdown, matched_sk, miss_req, miss_pref

_EDU_RANKS: tuple[tuple[str, int], ...] = (
    ("博士", 4),
    ("硕士", 3),
    ("研究生", 3),
    ("本科", 2),
    ("学士", 2),
    ("专科", 1),
    ("大专", 1),
)


def _parse_edu_rank(text: str | None) -> int | None:
    if not text:
        return None
    for kw, rank in _EDU_RANKS:
        if kw in text:
            return rank
    return None


def _parse_vector(raw_vec: Any) -> np.ndarray | None:
    if raw_vec is None:
        return None
    if isinstance(raw_vec, str):
        arr = np.asarray(json.loads(raw_vec), dtype=np.float32)
    else:
        arr = np.asarray(list(raw_vec), dtype=np.float32)
    if arr.size == 0:
        return None
    return arr


def _cosine_similarity(a: np.ndarray | None, b: np.ndarray | None) -> float:
    if a is None or b is None or a.shape != b.shape:
        return 0.0
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, float(np.dot(a, b) / (na * nb))))


def _normalize_scores_to_unit(raw_scores: dict[str, float]) -> dict[str, float]:
    if not raw_scores:
        return {}
    vals = list(raw_scores.values())
    lo = min(vals)
    hi = max(vals)
    if math.isclose(hi, lo, abs_tol=1e-9):
        return {k: (1.0 if hi > 0 else 0.5) for k in raw_scores}
    return {k: round((v - lo) / (hi - lo), 6) for k, v in raw_scores.items()}


def _normalize_rerank_scores(raw_scores: dict[str, float]) -> dict[str, float]:
    """Normalize reranker logits/probabilities cleanly into [0.0, 1.0]."""
    if not raw_scores:
        return {}
    vals = list(raw_scores.values())
    if all(0.0 <= v <= 1.0 for v in vals) and len(vals) == 1:
        return {k: round(float(v), 6) for k, v in raw_scores.items()}
    if all(0.0 <= v <= 1.0 for v in vals) and (max(vals) - min(vals) >= 0.05):
        return {k: round(float(v), 6) for k, v in raw_scores.items()}
    return _normalize_scores_to_unit(raw_scores)


def _extract_user_skill_set(resume: _ResumeInput) -> set[str]:
    alias_map, _ = load_skill_alias_map()
    skills_found: set[str] = set()

    profile = resume.parsed_profile or {}
    for sk in profile.get("extracted_skills", []) or []:
        if isinstance(sk, str) and sk.strip():
            canonical = alias_map.get(sk.strip().lower(), sk.strip())
            skills_found.add(canonical.lower())

    outbound_text = _resume_outbound(resume)
    for sk in extract_resume_skills(outbound_text):
        skills_found.add(sk.lower())
    return skills_found


def _compute_skill_match(
    job: _JobInput,
    user_skills_lower: set[str],
    *,
    domain_relation: str = "unknown",
) -> tuple[float, list[str], list[str], list[str]]:
    alias_map, _ = load_skill_alias_map()
    job_skills = job.job_skills or []

    if not job_skills:
        cache_key = _job_static_cache_key(job)
        sk_cache = get_job_inferred_skills_cache()
        inferred_tup: tuple[str, ...] | None = (
            sk_cache.get(cache_key) if cache_key is not None else None
        )
        if inferred_tup is None:
            inferred_list = extract_resume_skills(
                f"{job.title or ''}\n{(job.description_clean or '')[:1500]}"
            )
            inferred_tup = tuple(inferred_list)
            if cache_key is not None:
                sk_cache.set(cache_key, inferred_tup)
        inferred = list(inferred_tup)
        if not inferred:
            # Symmetric fallback across all major directions
            if domain_relation == "same":
                return 0.42, [], [], []
            if domain_relation == "adjacent":
                return 0.26, [], [], []
            low_fallback = 0.14 if user_skills_lower else 0.25
            return low_fallback, [], [], []
        matched = [s for s in inferred if s.lower() in user_skills_lower]
        missing = [s for s in inferred if s.lower() not in user_skills_lower]
        if not matched:
            return 0.0, [], missing, []
        eff_denom = max(1, min(len(inferred), 4))
        score = min(1.0, 0.30 + 0.70 * min(1.0, len(matched) / eff_denom))
        return round(max(0.0, min(1.0, score)), 4), matched, missing, []

    total_weight = 0.0
    matched_weight = 0.0
    matched_skills: list[str] = []
    missing_req: list[str] = []
    missing_pref: list[str] = []

    seen_names: set[str] = set()
    for jsk in job_skills:
        display_name = jsk.raw_skill_name
        canon_key = alias_map.get(display_name.strip().lower(), display_name.strip()).lower()
        if canon_key in seen_names:
            continue
        seen_names.add(canon_key)

        req_type = jsk.requirement_type or ("mandatory" if jsk.is_required else "preferred")
        weight = 2.0 if req_type == "mandatory" else (1.0 if req_type == "preferred" else 0.5)
        total_weight += weight

        if canon_key in user_skills_lower:
            matched_weight += weight
            matched_skills.append(display_name)
        else:
            if req_type == "mandatory":
                missing_req.append(display_name)
            elif req_type == "preferred":
                missing_pref.append(display_name)

    if total_weight == 0.0:
        return 0.15, matched_skills, missing_req, missing_pref

    return (
        round(max(0.0, min(1.0, matched_weight / total_weight)), 4),
        matched_skills,
        missing_req,
        missing_pref,
    )


def _infer_direction_preference_score(
    job: _JobInput,
    target_cats: list[str],
    user_skills_lower: set[str],
    *,
    domain_relation: str = "unknown",
    target_cat_pairs: list[tuple[str, str | None]] | None = None,
) -> float:
    """Symmetric category/direction fit across all 10 major directions."""
    del user_skills_lower
    _ensure_taxonomy_cache()
    job_cat = (job.category or "").strip().lower()
    job_dom = _CATEGORY_ALIAS_TO_DOMAIN.get(job_cat) if job_cat else None

    pairs = (
        target_cat_pairs
        if target_cat_pairs is not None
        else [(tc, _map_text_to_domain(tc)) for tc in target_cats]
    )
    if pairs:
        for tc, tc_dom in pairs:
            if job_cat and (job_cat == tc or job_cat in tc or tc in job_cat):
                return 1.0
            if tc_dom and job_dom and tc_dom == job_dom:
                return 0.96

    if domain_relation == "same":
        return 0.88
    if domain_relation == "adjacent":
        return 0.56
    if domain_relation == "general":
        return 0.38 if not pairs else 0.32
    if domain_relation == "cross":
        return 0.08
    return 0.25 if job_cat else 0.20


def _compute_preference_score(
    job: _JobInput,
    user: _UserInput,
    *,
    user_skills_lower: set[str] | None = None,
    domain_relation: str = "unknown",
    target_cities_norm: list[str] | None = None,
    target_cat_pairs: list[tuple[str, str | None]] | None = None,
) -> float:
    sub_scores: list[float] = []
    skills_set = user_skills_lower or set()

    target_cities = (
        target_cities_norm
        if target_cities_norm is not None
        else [normalize_city(c) for c in (user.target_cities or []) if c]
    )
    if target_cities:
        job_city = normalize_city(job.city)
        if not job_city:
            sub_scores.append(0.22)
        elif any(tc == job_city or tc in job_city or job_city in tc for tc in target_cities):
            sub_scores.append(1.0)
        else:
            sub_scores.append(0.25)
    else:
        sub_scores.append(0.40 if job.city else 0.25)

    target_cats = (
        [tc for tc, _ in target_cat_pairs]
        if target_cat_pairs is not None
        else [str(c).strip().lower() for c in (user.target_categories or []) if c]
    )
    sub_scores.append(
        _infer_direction_preference_score(
            job,
            target_cats,
            skills_set,
            domain_relation=domain_relation,
            target_cat_pairs=target_cat_pairs,
        )
    )

    if user.expected_salary_min is not None and user.expected_salary_min > 0:
        job_ceiling = job.salary_max or job.salary_min
        if job_ceiling is None:
            sub_scores.append(0.25)
        elif job_ceiling >= user.expected_salary_min:
            sub_scores.append(1.0)
        else:
            sub_scores.append(round(max(0.0, job_ceiling / user.expected_salary_min), 4))
    else:
        sub_scores.append(0.40 if (job.salary_max or job.salary_min or job.salary_raw) else 0.25)

    return round(sum(sub_scores) / len(sub_scores), 4)


def _parse_months(raw: Any) -> int | None:
    if isinstance(raw, str) and raw.strip().isdecimal():
        try:
            return int(raw)
        except ValueError:  # Oversized integer literal.
            return None
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    return raw if type(raw) is int and raw >= 0 else None


def _evaluate_hard_gates(
    job: _JobInput,
    user: _UserInput,
    resume: _ResumeInput,
) -> tuple[GateStatus, list[GateCheckItem], list[str]]:
    """Three-state hard qualification gate (`pass / fail / unknown`).

    Red Line:
    - ONLY when the JD requirement has `evidence.status == "verified"` (Tier 1/2)
      AND the user explicitly fails to meet it may a dimension be marked `"fail"`.
    - Anything with `needs_review`, `unverified`, or missing JD/user evidence is `"unknown"`.
    """
    hr = (
        job.hard_requirements if isinstance(job, _ScoringJob)
        else (job.extracted_payload or {}).get("hard_requirements")
    ) or {}
    checks: list[GateCheckItem] = []
    unknown_reasons: list[str] = []

    # 1. Education gate
    deg_obj = hr.get("degree")
    deg_ev_status = ((deg_obj or {}).get("evidence") or {}).get("status") if isinstance(deg_obj, dict) else None
    deg_raw = (deg_obj.get("raw_value") if isinstance(deg_obj, dict) else None) or job.degree_requirement
    user_edu = user.education_level

    if deg_obj is None and not job.degree_requirement:
        checks.append(
            GateCheckItem(
                dimension="education",
                status="unknown",
                job_requirement=None,
                user_value=user_edu,
                verification_status=None,
                reason="JD 未明确提及学历门槛",
            )
        )
    elif deg_ev_status != "verified":
        reason = f"学历要求 '{deg_raw}' 未通过 Tier 1/2 证据核验 (status={deg_ev_status or 'unverified'})"
        unknown_reasons.append(reason)
        checks.append(
            GateCheckItem(
                dimension="education",
                status="unknown",
                job_requirement=str(deg_raw) if deg_raw else None,
                user_value=user_edu,
                verification_status=deg_ev_status,
                reason=reason,
            )
        )
    else:
        req_rank = _parse_edu_rank(str(deg_raw))
        usr_rank = _parse_edu_rank(user_edu)
        if req_rank is None or usr_rank is None:
            reason = "用户学历或岗位学历表述无法确定性比较"
            unknown_reasons.append(reason)
            checks.append(
                GateCheckItem(
                    dimension="education",
                    status="unknown",
                    job_requirement=str(deg_raw),
                    user_value=user_edu,
                    verification_status="verified",
                    reason=reason,
                )
            )
        elif usr_rank >= req_rank:
            checks.append(
                GateCheckItem(
                    dimension="education",
                    status="pass",
                    job_requirement=str(deg_raw),
                    user_value=user_edu,
                    verification_status="verified",
                    reason="满足已核验学历要求",
                )
            )
        else:
            checks.append(
                GateCheckItem(
                    dimension="education",
                    status="fail",
                    job_requirement=str(deg_raw),
                    user_value=user_edu,
                    verification_status="verified",
                    reason=f"不满足已核验学历要求（要求 {deg_raw}，当前 {user_edu}）",
                )
            )

    # 2. Graduation cohort gate
    coh_obj = hr.get("graduation_cohort")
    coh_ev_status = ((coh_obj or {}).get("evidence") or {}).get("status") if isinstance(coh_obj, dict) else None
    coh_raw = (coh_obj.get("raw_value") if isinstance(coh_obj, dict) else None) or job.graduation_cohort
    user_cohort = user.graduation_cohort or resume.graduation_cohort

    if coh_obj is None and not job.graduation_cohort:
        checks.append(
            GateCheckItem(
                dimension="graduation_cohort",
                status="unknown",
                job_requirement=None,
                user_value=user_cohort,
                verification_status=None,
                reason="JD 未明确提及毕业届别限制",
            )
        )
    elif coh_ev_status != "verified":
        reason = f"届别要求 '{coh_raw}' 未通过 Tier 1/2 证据核验 (status={coh_ev_status or 'unverified'})"
        unknown_reasons.append(reason)
        checks.append(
            GateCheckItem(
                dimension="graduation_cohort",
                status="unknown",
                job_requirement=str(coh_raw) if coh_raw else None,
                user_value=user_cohort,
                verification_status=coh_ev_status,
                reason=reason,
            )
        )
    else:
        req_coh = normalize_cohort(str(coh_raw))
        usr_coh = normalize_cohort(user_cohort)
        if not req_coh or not usr_coh:
            reason = "用户毕业届别未填写，待核验"
            unknown_reasons.append(reason)
            checks.append(
                GateCheckItem(
                    dimension="graduation_cohort",
                    status="unknown",
                    job_requirement=str(coh_raw),
                    user_value=user_cohort,
                    verification_status="verified",
                    reason=reason,
                )
            )
        elif req_coh == usr_coh:
            checks.append(
                GateCheckItem(
                    dimension="graduation_cohort",
                    status="pass",
                    job_requirement=str(coh_raw),
                    user_value=user_cohort,
                    verification_status="verified",
                    reason="满足已核验毕业届别要求",
                )
            )
        else:
            checks.append(
                GateCheckItem(
                    dimension="graduation_cohort",
                    status="fail",
                    job_requirement=str(coh_raw),
                    user_value=user_cohort,
                    verification_status="verified",
                    reason=f"届别不匹配（要求 {coh_raw}，当前 {user_cohort}）",
                )
            )

    # 3. Minimum internship months gate
    months_obj = hr.get("min_internship_months")
    months_ev_status = ((months_obj or {}).get("evidence") or {}).get("status") if isinstance(months_obj, dict) else None
    months_raw = months_obj.get("raw_value") if isinstance(months_obj, dict) else None

    if months_obj is None or months_raw is None:
        checks.append(
            GateCheckItem(
                dimension="min_internship_months",
                status="unknown",
                job_requirement=None,
                user_value=str(user.available_months) if user.available_months is not None else None,
                verification_status=None,
                reason="JD 未明确要求最低实习月数",
            )
        )
    elif months_ev_status != "verified":
        reason = f"最低实习月数要求 ({months_raw}个月) 未通过 Tier 1/2 核验 (status={months_ev_status or 'unverified'})"
        unknown_reasons.append(reason)
        checks.append(
            GateCheckItem(
                dimension="min_internship_months",
                status="unknown",
                job_requirement=str(months_raw),
                user_value=str(user.available_months) if user.available_months is not None else None,
                verification_status=months_ev_status,
                reason=reason,
            )
        )
    else:
        required_months = _parse_months(months_raw)
        if required_months is None or user.available_months is None:
            reason = (
                "JD 最低实习月数格式无效，待核验"
                if required_months is None else "用户可实习月数未填写，待核验"
            )
            unknown_reasons.append(reason)
            checks.append(
                GateCheckItem(
                    dimension="min_internship_months",
                    status="unknown",
                    job_requirement=str(months_raw),
                    user_value=str(user.available_months) if user.available_months is not None else None,
                    verification_status="verified",
                    reason=reason,
                )
            )
        elif user.available_months >= required_months:
            checks.append(
                GateCheckItem(
                    dimension="min_internship_months",
                    status="pass",
                    job_requirement=str(months_raw),
                    user_value=str(user.available_months),
                    verification_status="verified",
                    reason="满足已核验最低实习时长要求",
                )
            )
        else:
            checks.append(
                GateCheckItem(
                    dimension="min_internship_months",
                    status="fail",
                    job_requirement=str(months_raw),
                    user_value=str(user.available_months),
                    verification_status="verified",
                    reason=f"可用实习月数不足（要求 {months_raw} 个月，当前 {user.available_months} 个月）",
                )
            )

    statuses = {c.status for c in checks}
    if "fail" in statuses:
        overall: GateStatus = "fail"
    elif unknown_reasons or "unknown" in statuses and "pass" not in statuses:
        overall = "unknown"
    elif "unknown" in statuses:
        overall = "unknown"
    else:
        overall = "pass"

    return overall, checks, unknown_reasons


def _hybrid_recall(
    index: BM25JobIndex | None,
    query_text: str,
    jobs: dict[str, _ScoringJob],
    dense_rows: list[tuple[str, Any]],
    *,
    query_vec: np.ndarray | None,
) -> tuple[dict[str, float], dict[str, float]]:
    """Search a snapshot of the global index; preserve global BM25 ranks after filtering."""
    bm25_raw = index.search(query_text, top_k=max(len(jobs), 50)) if index and query_text else []
    bm25_hits = [
        RankedDoc(doc_id=h.doc_id, score=h.score, rank=i + 1)
        for i, h in enumerate(bm25_raw) if h.doc_id in jobs
    ]
    dense: dict[str, float] = {}
    for jid, value in dense_rows:
        if jid not in jobs:
            continue
        # PostgreSQL returns cosine similarity; the offline adapter returns raw vectors.
        sim = (
            _cosine_similarity(query_vec, _parse_vector(value)) if query_vec is not None
            else max(0.0, min(1.0, float(value or 0.0)))
        )
        if sim > dense.get(jid, 0.0):
            dense[jid] = sim
    dense_hits = [
        RankedDoc(doc_id=jid, score=sim, rank=i + 1)
        for i, (jid, sim) in enumerate(sorted(dense.items(), key=lambda x: -x[1]))
    ]
    hits = reciprocal_rank_fusion(bm25_hits, dense_hits, k=60, top_k=len(jobs))
    # Dict order is the rerank order, including zero-recall jobs in SQL order.
    rrf = {h.doc_id: h.rrf_score for h in hits}
    for jid in jobs:
        rrf.setdefault(jid, 0.0)
    return dense, rrf


def _score_candidates(
    jobs: dict[str, _ScoringJob],
    *,
    user: _ScoringUser,
    resume: _ScoringResume,
    dense_sim_map: dict[str, float],
    rrf_map: dict[str, float],
    reranked: dict[str, float],
    active_embedding_model: str,
) -> tuple[list[RecommendationItem], list[RecommendationItem]]:
    tiebreak = _normalize_scores_to_unit(rrf_map)
    tiebreak.update(_normalize_rerank_scores(reranked))
    if len(dense_sim_map) < len(jobs):
        resume.tokens = _resume_tokens(resume)
    user_skills = _extract_user_skill_set(resume)
    domains = _infer_user_domains(user, resume, user_skills)
    cities = [normalize_city(c) for c in user.target_cities if c]
    categories = [str(c).strip().lower() for c in user.target_categories if c]
    pairs = [(c, _map_text_to_domain(c)) for c in categories]

    primary: list[RecommendationItem] = []
    gated: list[RecommendationItem] = []
    for jid, job in jobs.items():
        breakdown, matched, missing_req, missing_pref = compute_job_match_breakdown(
            job=job,
            resume=resume,
            user=user,
            precomputed_cosine=dense_sim_map.get(jid),
            user_skills_lower=user_skills,
            user_domains=domains,
            target_cities_norm=cities,
            target_cat_pairs=pairs,
            skip_orm_embeddings=True,
            active_embedding_model=active_embedding_model,
        )
        status, checks, reasons = _evaluate_hard_gates(job, user, resume)
        pub_utc, days_since, is_stale = compute_staleness_fields(job.published_at)
        item = RecommendationItem(
            job_id=job.id,
            title=job.title,
            company_name=job.company_name,
            city=job.city,
            category=job.category,
            salary_raw=job.salary_raw,
            source_platforms=job.source_platforms,
            published_at=pub_utc,
            days_since_published=days_since,
            is_potentially_stale=is_stale,
            match_score=breakdown.match_score,
            score_breakdown=breakdown,
            gate_status=status,
            gate_checks=checks,
            unknown_reasons=reasons,
            matched_skills=matched,
            missing_required_skills=missing_req,
            missing_preferred_skills=missing_pref,
        )
        (gated if status == "fail" else primary).append(item)

    def sort_key(item: RecommendationItem) -> tuple[float, float, str]:
        jid = str(item.job_id)
        return -item.match_score, -tiebreak[jid], jid

    primary.sort(key=sort_key)
    gated.sort(key=sort_key)
    return primary, gated


class RecommendationService:
    """Orchestrates the 4-stage recommendation funnel and bilingual match evidence."""

    def __init__(
        self,
        *,
        db_session: AsyncSession,
        bm25_manager: BM25IndexManager,
        reranker_provider: RerankerProvider | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.db = db_session
        self.bm25_manager = bm25_manager
        self.safe_reranker = SafeReranker(reranker_provider)
        self.embedding_provider = embedding_provider

    async def recommend(
        self,
        req: RecommendationRequest,
        user: UserProfile,
        resume: Resume,
    ) -> RecommendationResponse:
        t_total_0 = time.perf_counter()
        settings = get_settings()
        has_loaded_resume_embeddings = "embeddings" not in inspect(resume).unloaded
        vectors_enabled = self.embedding_provider is not None or (
            has_loaded_resume_embeddings and bool(resume.embeddings)
        )
        active_embedding_model = (
            str(getattr(self.embedding_provider, "model", None) or settings.embedding_model)
            if vectors_enabled
            else "none"
        )
        active_reranker_model = (
            str(getattr(self.safe_reranker.provider, "model", None) or settings.reranker_model)
            if self.safe_reranker.provider is not None
            else "none"
        )

        # Compute deterministic cache key inputs BEFORE invoking any external APIs
        outbound_text = _resume_outbound(resume)
        query_text = outbound_text
        if not query_text:
            query_text = f"{resume.major or ''} {resume.graduation_cohort or ''}".strip()
        resume_content_hash = compute_resume_content_hash(resume.file_hash, query_text)
        profile_fp = compute_profile_fingerprint(user)

        corpus_row = (
            await self.db.execute(
                select(func.count(Job.id), func.max(Job.updated_at)).where(
                    Job.is_active.is_(True)
                )
            )
        ).one()
        corpus_version = f"{int(corpus_row[0] or 0)}:{corpus_row[1].isoformat() if corpus_row[1] else 'none'}"

        _ensure_taxonomy_cache()
        reranker_limit = max(1, int(settings.reranker_candidate_limit))
        extracted_skills = (resume.parsed_profile or {}).get("extracted_skills") or []
        # Scoring inputs can change without changing the outbound embedding text.
        resume_features = json.dumps([resume.major, resume.graduation_cohort, extracted_skills])
        resume_key = (resume.id, resume_content_hash, compute_resume_content_hash(None, resume_features))
        rec_cache = get_rec_result_cache()
        rec_cache_key = (
            str(user.id),
            resume_key,
            profile_fp,
            active_embedding_model,
            active_reranker_model,
            self.safe_reranker.cache_key,
            reranker_limit,
            _TAXONOMY_CACHE_MTIME,
            (req.city or "").strip().lower(),
            (req.category or "").strip().lower(),
            (req.source_platform or "").strip().lower(),
            (req.keyword or "").strip().lower(),
            req.published_within_days,
            corpus_version,
        )
        cached_pool = rec_cache.get(rec_cache_key)
        if isinstance(cached_pool, _FallbackPool) and time.monotonic() >= cached_pool.retry_at:
            cached_pool = None
        if cached_pool is not None:
            session_id = uuid.uuid4()
            full_primary_len = len(cached_pool.primary_items)
            full_gated_len = len(cached_pool.gated_out_items)
            sliced_primary = cached_pool.primary_items[req.offset : req.offset + req.top_k]
            total_ms = int((time.perf_counter() - t_total_0) * 1000)
            return RecommendationResponse(
                session_id=session_id,
                primary_items=sliced_primary,
                gated_out_items=cached_pool.gated_out_items,
                total_matched=full_primary_len + full_gated_len,
                total_primary=full_primary_len,
                has_more=(req.offset + len(sliced_primary)) < full_primary_len,
                reranker_used=cached_pool.reranker_used,
                reranker_fallback=cached_pool.reranker_fallback,
                fallback_notice=cached_pool.fallback_notice,
                cache_hit=True,
                timing_ms=RecommendationTiming(
                    sql_filter_ms=0,
                    recall_rrf_ms=0,
                    rerank_ms=0,
                    scoring_gate_ms=0,
                    total_ms=total_ms,
                ),
            )

        # Wrap cold computation in async single-flight to coalesce concurrent duplicate
        # requests (e.g. React StrictMode double-mount or rapid clicks) with try/finally cleanup.
        stage_timing: dict[str, int] = {
            "sql_filter_ms": 0,
            "recall_rrf_ms": 0,
            "rerank_ms": 0,
            "scoring_gate_ms": 0,
        }

        async def _compute_pool() -> CachedRecommendationPool | None:
            # ------------------------------------------------------------------
            # Stage 1: SQL Filtering (NO ORM hydration of 2,020 JobEmbedding blobs)
            # ------------------------------------------------------------------
            t1 = time.perf_counter()
            eff_pub_expr = effective_published_at_expr().label("published_at")
            stmt = select(
                Job.id, Job.title, Job.company_name, Job.city, Job.category,
                Job.salary_raw, Job.salary_min, Job.salary_max, Job.degree_requirement,
                Job.graduation_cohort, Job.updated_at, Job.description_clean,
                Job.extracted_payload["hard_requirements"].label("hard_requirements"),
                eff_pub_expr,
            ).where(Job.is_active.is_(True))
            if req.city and req.city.strip():
                stmt = stmt.where(Job.city.ilike(f"%{req.city.strip()}%"))
            if req.category and req.category.strip():
                cat_aliases = expand_category_filter(req.category.strip())
                stmt = stmt.where(Job.category.in_(cat_aliases))
            if req.keyword and req.keyword.strip():
                stmt = stmt.where(Job.title.ilike(f"%{req.keyword.strip()}%"))
            if req.source_platform and req.source_platform.strip():
                exists_subq = (
                    select(JobSourceLink.job_id)
                    .join(JobSource, JobSource.id == JobSourceLink.source_id)
                    .where(
                        JobSourceLink.job_id == Job.id,
                        JobSource.source_platform == req.source_platform.strip(),
                    )
                    .exists()
                )
                stmt = stmt.where(exists_subq)

            if req.published_within_days is not None:
                stmt = stmt.where(eff_pub_expr >= utc_cutoff_for_days(req.published_within_days))

            rows = await self.db.execute(
                stmt.order_by(eff_pub_expr.desc().nullslast(), Job.created_at.desc())
            )
            job_by_id = {str(row["id"]): _ScoringJob(**row) for row in rows.mappings()}
            if not job_by_id:
                stage_timing["sql_filter_ms"] = int((time.perf_counter() - t1) * 1000)
                return None

            is_pg = _is_postgres_session(self.db)
            # Avoid oversized bind lists without ever truncating the candidate set.
            candidate_ids = (
                [job.id for job in job_by_id.values()]
                if len(job_by_id) <= (10000 if is_pg else 900)
                else stmt.with_only_columns(Job.id)
            )
            skills = await self.db.execute(
                select(JobSkill.job_id, JobSkill.raw_skill_name, JobSkill.requirement_type, JobSkill.is_required)
                .where(JobSkill.job_id.in_(candidate_ids))
            )
            for job_id, name, req_type, required in skills:
                job = job_by_id.get(str(job_id))
                if job is not None:
                    job.job_skills.append(_ScoringSkill(name, req_type, required))
            sources = await self.db.execute(
                select(JobSourceLink.job_id, JobSource.source_platform)
                .join(JobSource, JobSource.id == JobSourceLink.source_id)
                .where(JobSourceLink.job_id.in_(candidate_ids))
            )
            for job_id, platform in sources:
                job = job_by_id.get(str(job_id))
                if job is not None and platform not in job.source_platforms:
                    job.source_platforms.append(platform)
            stage_timing["sql_filter_ms"] = int((time.perf_counter() - t1) * 1000)

            # ------------------------------------------------------------------
            # Stage 2: Dual-Channel Hybrid Recall (BM25 + lightweight 1024-d Vector) + RRF(k=60)
            # ------------------------------------------------------------------
            t2 = time.perf_counter()

            # Only search a fresh global index (never build from a filtered subset).
            index = None
            if query_text:
                await self.bm25_manager.ensure_fresh(
                    self.db,
                    corpus_version=corpus_version,
                    cache_dir=DEFAULT_BM25_CACHE_DIR if is_pg else None,
                )
                index = self.bm25_manager.current_index

            # Layer 1 cache: resolve 1024-d resume query vector strictly within active_embedding_model space
            query_vec: np.ndarray | None = None
            if vectors_enabled:
                qvec_cache = get_query_vector_cache()
                qvec_key = (resume_key, active_embedding_model)
                query_vec = qvec_cache.get(qvec_key)
                if query_vec is None:
                    if has_loaded_resume_embeddings:
                        stored_vec = next(
                            (
                                e.embedding
                                for e in resume.embeddings
                                if e.model_name == active_embedding_model
                            ),
                            None,
                        )
                    else:
                        stored_vec = (
                            await self.db.execute(
                                select(ResumeEmbedding.embedding).where(
                                    ResumeEmbedding.resume_id == resume.id,
                                    ResumeEmbedding.model_name == active_embedding_model,
                                ).limit(1)
                            )
                        ).scalar_one_or_none()
                    if stored_vec is not None:
                        query_vec = _parse_vector(stored_vec)
                        if query_vec is not None:
                            qvec_cache.set(qvec_key, query_vec)
                    elif self.embedding_provider is not None and query_text:
                        raw_vec = await embed_single_text(
                            self.embedding_provider, query_text, as_query=True
                        )
                        query_vec = _parse_vector(raw_vec)
                        if query_vec is not None:
                            qvec_cache.set(qvec_key, query_vec)
                            self.db.add(
                                ResumeEmbedding(
                                    resume_id=resume.id,
                                    chunk_id="outbound_summary",
                                    section_type="outbound",
                                    model_name=active_embedding_model,
                                    embedding=list(raw_vec),
                                )
                            )

            # Lightweight dense similarity (zero JobEmbedding ORM hydration)
            dense_rows = []
            if query_vec is not None:
                value = (
                    (1.0 - JobEmbedding.embedding.cosine_distance(query_vec.tolist())).label("sim")
                    if is_pg else JobEmbedding.embedding
                )
                result = await self.db.execute(
                    select(JobEmbedding.job_id, value).where(
                        JobEmbedding.model_name == active_embedding_model,
                        JobEmbedding.job_id.in_(candidate_ids),
                    )
                )
                dense_rows = [(str(jid), val) for jid, val in result]

            dense_sim_map, rrf_map = await asyncio.to_thread(
                _hybrid_recall, index, query_text, job_by_id, dense_rows,
                query_vec=None if is_pg else query_vec,
            )

            stage_timing["recall_rrf_ms"] = int((time.perf_counter() - t2) * 1000)

            # ------------------------------------------------------------------
            # Stage 3: Cross-Encoder Reranker on Top-N COMPACT truncated JD docs
            # (strictly capped at RERANKER_CANDIDATE_LIMIT, default 30)
            # ------------------------------------------------------------------
            t3 = time.perf_counter()
            rerank_ids = list(rrf_map)[:reranker_limit] if self.safe_reranker.provider is not None else []
            if rerank_ids:
                chunks = await self.db.execute(
                    select(Job.id, Job.description_chunks).where(
                        Job.id.in_([job_by_id[jid].id for jid in rerank_ids])
                    )
                )
                for job_id, job_chunks in chunks:
                    job_by_id[str(job_id)].description_chunks = job_chunks
            pool_docs = [build_compact_reranker_doc(job_by_id[jid]) for jid in rerank_ids]
            rerank_outcome = await self.safe_reranker.rerank_or_fallback(
                query_text, pool_docs, top_n=len(pool_docs),
            )
            stage_timing["rerank_ms"] = int((time.perf_counter() - t3) * 1000)

            # Stage 4: score, gate and sort ALL candidates before slicing any page.
            t4 = time.perf_counter()
            primary_items, gated_out_items = await asyncio.to_thread(
                _score_candidates,
                job_by_id,
                user=_ScoringUser(
                    education_level=user.education_level,
                    graduation_cohort=user.graduation_cohort,
                    available_months=user.available_months,
                    expected_salary_min=user.expected_salary_min,
                    target_cities=list(user.target_cities or []),
                    target_categories=list(user.target_categories or []),
                ),
                resume=_ScoringResume(
                    major=resume.major,
                    graduation_cohort=resume.graduation_cohort,
                    parsed_profile={"extracted_skills": extracted_skills},
                    outbound_text=outbound_text,
                ),
                dense_sim_map=dense_sim_map,
                rrf_map=rrf_map,
                reranked={
                    rerank_ids[sc.index]: sc.relevance_score for sc in rerank_outcome.scores or []
                },
                active_embedding_model=active_embedding_model,
            )
            pool_type = _FallbackPool if rerank_outcome.reranker_fallback else CachedRecommendationPool
            pool = pool_type(
                primary_items=primary_items,
                gated_out_items=gated_out_items,
                reranker_used=rerank_outcome.reranker_used,
                reranker_fallback=rerank_outcome.reranker_fallback,
                fallback_notice=rerank_outcome.fallback_notice,
            )
            rec_cache.set(rec_cache_key, pool)

            stage_timing["scoring_gate_ms"] = int((time.perf_counter() - t4) * 1000)
            return pool

        pool, was_coalesced = await get_rec_single_flight().run(rec_cache_key, _compute_pool)
        session_id = uuid.uuid4()
        if pool is None:
            return RecommendationResponse(
                session_id=session_id,
                primary_items=[],
                gated_out_items=[],
                total_matched=0,
                total_primary=0,
                has_more=False,
                reranker_used=False,
                reranker_fallback=False,
                cache_hit=was_coalesced,
                timing_ms=RecommendationTiming(
                    sql_filter_ms=stage_timing["sql_filter_ms"],
                    recall_rrf_ms=0,
                    rerank_ms=0,
                    scoring_gate_ms=0,
                    total_ms=int((time.perf_counter() - t_total_0) * 1000),
                ),
            )

        full_primary = pool.primary_items
        full_gated = pool.gated_out_items
        total_primary = len(full_primary)
        total_matched = total_primary + len(full_gated)
        sliced_primary = full_primary[req.offset : req.offset + req.top_k]
        has_more = (req.offset + len(sliced_primary)) < total_primary

        if not was_coalesced:
            # Persist recommendation impressions telemetry (bounded for large categories)
            impression_items = sliced_primary + (full_gated[:20] if req.offset == 0 else [])
            for rank_idx, item in enumerate(impression_items, start=req.offset + 1):
                self.db.add(
                    RecommendationImpression(
                        session_id=session_id,
                        user_id=user.id,
                        resume_id=resume.id,
                        job_id=item.job_id,
                        rank_position=rank_idx,
                        base_score=item.match_score,
                        score_breakdown=item.score_breakdown.model_dump(),
                        gate_status=item.gate_status,
                        reranker_used=pool.reranker_used,
                        reranker_fallback=pool.reranker_fallback,
                    )
                )
            await self.db.commit()

        total_ms = int((time.perf_counter() - t_total_0) * 1000)

        return RecommendationResponse(
            session_id=session_id,
            primary_items=sliced_primary,
            gated_out_items=full_gated,
            total_matched=total_matched,
            total_primary=total_primary,
            has_more=has_more,
            reranker_used=pool.reranker_used,
            reranker_fallback=pool.reranker_fallback,
            fallback_notice=pool.fallback_notice,
            cache_hit=was_coalesced,
            timing_ms=RecommendationTiming(
                sql_filter_ms=stage_timing["sql_filter_ms"],
                recall_rrf_ms=stage_timing["recall_rrf_ms"],
                rerank_ms=stage_timing["rerank_ms"],
                scoring_gate_ms=stage_timing["scoring_gate_ms"],
                total_ms=total_ms,
            ),
        )

    def build_match_evidence(
        self,
        *,
        job: Job,
        resume: Resume,
        user: UserProfile,
    ) -> MatchEvidenceDetail:
        """Build dual-sided evidence payload for MatchEvidenceDrawer."""
        active_embedding_model = str(get_settings().embedding_model)
        user_skills_lower = _extract_user_skill_set(resume)
        breakdown, matched_sk, miss_req, miss_pref = compute_job_match_breakdown(
            job=job,
            resume=resume,
            user=user,
            active_embedding_model=active_embedding_model,
        )
        gate_status, gate_checks, _ = _evaluate_hard_gates(job, user, resume)

        # Collect highlight spans anchored by [start_offset, end_offset)
        highlights_by_chunk: dict[str, list[EvidenceHighlightSpan]] = {}
        for jsk in job.job_skills or []:
            if (
                jsk.chunk_id
                and jsk.start_offset is not None
                and jsk.end_offset is not None
                and jsk.end_offset > jsk.start_offset
            ):
                highlights_by_chunk.setdefault(jsk.chunk_id, []).append(
                    EvidenceHighlightSpan(
                        chunk_id=jsk.chunk_id,
                        start_offset=jsk.start_offset,
                        end_offset=jsk.end_offset,
                        label=jsk.raw_skill_name,
                        category="skill",
                        verification_status=jsk.verification_status,
                        verification_tier=jsk.verification_tier,
                    )
                )

        hr = (job.extracted_payload or {}).get("hard_requirements") or {}
        for dim_name in ("degree", "graduation_cohort", "min_internship_months"):
            req_obj = hr.get(dim_name)
            if not isinstance(req_obj, dict):
                continue
            ev = req_obj.get("evidence") or {}
            cid = ev.get("chunk_id") or req_obj.get("source_chunk_id")
            st = ev.get("start_offset")
            ed = ev.get("end_offset")
            if cid and st is not None and ed is not None and int(ed) > int(st):
                highlights_by_chunk.setdefault(str(cid), []).append(
                    EvidenceHighlightSpan(
                        chunk_id=str(cid),
                        start_offset=int(st),
                        end_offset=int(ed),
                        label=f"{dim_name}:{req_obj.get('raw_value')}",
                        category="hard_requirement",
                        verification_status=str(ev.get("status", "unverified")),
                        verification_tier=ev.get("tier"),
                    )
                )

        raw_chunks = job.description_chunks or [
            {"chunk_id": "c1", "text": job.description_clean}
        ]

        # Deterministically anchor any matched/missing skills that lack pre-computed offsets
        # (including alias surface forms like C++/CPP, LLM/大模型, Go/Golang) onto JD clauses.
        alias_map, _ = load_skill_alias_map()
        canon_to_variants: dict[str, list[str]] = {}
        for variant_low, canon_name in alias_map.items():
            canon_to_variants.setdefault(canon_name.lower(), []).append(variant_low)
        for variants in canon_to_variants.values():
            variants.sort(key=len, reverse=True)

        skill_targets: list[tuple[str, str]] = [
            *[(sk, "verified") for sk in matched_sk],
            *[(sk, "needs_review") for sk in (miss_req + miss_pref)],
        ]
        for sk_label, ver_status in skill_targets:
            canon_low = alias_map.get(sk_label.strip().lower(), sk_label.strip()).lower()
            candidates = list(
                dict.fromkeys([sk_label.strip().lower(), *canon_to_variants.get(canon_low, [])])
            )
            candidates = [c for c in candidates if c]
            if not candidates:
                continue

            for ch in raw_chunks:
                cid = str(ch["chunk_id"])
                c_text = str(ch["text"])
                existing_spans = highlights_by_chunk.setdefault(cid, [])
                for cand in candidates:
                    esc = re.escape(cand)
                    pref = r"(?<![A-Za-z0-9_])" if cand[0].isascii() and cand[0].isalnum() else ""
                    suff = (
                        r"(?![A-Za-z0-9_+.#])"
                        if cand[-1].isascii() and cand[-1].isalnum()
                        else ""
                    )
                    for m in re.finditer(f"{pref}{esc}{suff}", c_text, flags=re.IGNORECASE):
                        st, ed = m.start(), m.end()
                        if any(
                            not (ed <= ex.start_offset or st >= ex.end_offset)
                            for ex in existing_spans
                        ):
                            continue
                        existing_spans.append(
                            EvidenceHighlightSpan(
                                chunk_id=cid,
                                start_offset=st,
                                end_offset=ed,
                                label=sk_label,
                                category="skill",
                                verification_status=ver_status,
                                verification_tier=1,
                            )
                        )

        jd_chunks = [
            AnnotatedJdChunk(
                chunk_id=str(c["chunk_id"]),
                text=str(c["text"]),
                highlights=highlights_by_chunk.get(str(c["chunk_id"]), []),
            )
            for c in raw_chunks
        ]

        # Match sanitized resume chunks containing user skills / matched skills
        sanitized_r_chunks = sanitize_resume_chunks(resume.resume_chunks or [])
        search_terms = sorted(
            {s for s in (matched_sk + list(user_skills_lower)) if s},
            key=len,
            reverse=True,
        )
        matched_r_chunks: list[MatchedResumeChunk] = []
        for rc in sanitized_r_chunks:
            text_val = rc["text"]
            hit_terms = [
                term
                for term in search_terms
                if re.search(re.escape(term), text_val, flags=re.IGNORECASE)
            ]
            if hit_terms or rc["section"] in ("education", "skills", "projects", "internships"):
                matched_r_chunks.append(
                    MatchedResumeChunk(
                        chunk_id=rc["chunk_id"],
                        section=rc["section"],
                        text=text_val,
                        matched_terms=hit_terms,
                    )
                )

        ordered_links = sorted(
            job.source_links or [], key=lambda lnk: (not lnk.is_primary, lnk.created_at)
        )
        source_urls = [
            lnk.source.url
            for lnk in ordered_links
            if lnk.source is not None and lnk.source.url
        ]
        apply_channels = extract_apply_channels(
            description_clean=job.description_clean,
            description_chunks=job.description_chunks,
            source_urls=source_urls,
        )

        return MatchEvidenceDetail(
            job_id=job.id,
            resume_id=resume.id,
            title=job.title,
            company_name=job.company_name,
            score_breakdown=breakdown,
            gate_status=gate_status,
            gate_checks=gate_checks,
            matched_skills=matched_sk,
            missing_required_skills=miss_req,
            missing_preferred_skills=miss_pref,
            jd_chunks=jd_chunks,
            resume_chunks=matched_r_chunks,
            apply_channels=apply_channels,
        )
