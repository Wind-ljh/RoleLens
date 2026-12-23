"""Four-stage recommendation engine: SQL Filter -> Hybrid RRF -> BGE-Reranker -> Score & Gate."""

from __future__ import annotations

import json
import math
import re
import time
import uuid
from typing import Any

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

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
    resolve_effective_published_at,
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
    DEFAULT_BM25_CACHE_DIR,
    EmbeddingProvider,
    RankedDoc,
    TechAwareTokenizer,
    reciprocal_rank_fusion,
)
from worker.pipelines.dedup import normalize_city, normalize_cohort

SCORING_MODEL_VERSION = "3.0.0"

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


def _infer_user_domains(
    user: UserProfile,
    resume: Resume,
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
        resume_text = build_outbound_resume_text(resume.resume_chunks or [])[:1200].lower()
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


def _job_static_cache_key(job: Job) -> tuple[str, str, float | None] | None:
    if job.id is None:
        return None
    upd = job.updated_at.isoformat() if job.updated_at is not None else "none"
    return (str(job.id), upd, _TAXONOMY_CACHE_MTIME)


def _infer_job_domains(
    job: Job,
    job_skills: list[JobSkill],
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


def _compute_semantic_score(
    job: Job,
    resume: Resume,
    *,
    query_vec: np.ndarray | None = None,
    precomputed_cosine: float | None = None,
    skip_orm_embeddings: bool = False,
    user_skills_lower: set[str] | None = None,
    domain_relation: str = "unknown",
    active_embedding_model: str | None = None,
) -> float:
    """Deterministic single-source semantic & domain similarity score in [0.0, 1.0]."""
    tok = _get_shared_tokenizer()
    target_model = active_embedding_model or ""

    if precomputed_cosine is not None and precomputed_cosine > 0.0:
        return _calibrate_embedding_cosine(precomputed_cosine, model_name=target_model)

    if not skip_orm_embeddings:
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

    resume_parts: list[str] = []
    outbound_text = build_outbound_resume_text(resume.resume_chunks or [])
    if outbound_text:
        resume_parts.append(outbound_text)
    extracted_skills = (resume.parsed_profile or {}).get("extracted_skills") or []
    if isinstance(extracted_skills, list) and extracted_skills:
        resume_parts.append(" ".join(str(s) for s in extracted_skills if s))
    resume_text = "\n".join(resume_parts).strip()
    job_title = (job.title or "").strip()
    job_text = f"{job_title}\n{job.description_clean or ''}".strip()

    if not resume_text or not job_text:
        return 0.25

    def _meaningful_tokens(txt: str) -> set[str]:
        out: set[str] = set()
        for t in tok.tokenize(txt):
            low = t.lower().strip()
            if not low or low in _GENERIC_BOILERPLATE_TOKENS:
                continue
            if len(low) >= 2 or (low.isascii() and low.isalpha()):
                out.add(low)
        return out

    r_set = _meaningful_tokens(resume_text)
    j_set = _meaningful_tokens(job_text)
    t_set = _meaningful_tokens(job_title)
    if not r_set or not j_set:
        return 0.22

    overlap_tokens = r_set & j_set
    overlap = len(overlap_tokens)
    title_overlap = len(r_set & t_set)

    denom_cov = max(4, min(len(r_set), len(j_set), 18))
    coverage = min(1.0, overlap / denom_cov)
    jaccard = overlap / max(1, len(r_set | j_set))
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
    job: Job,
    resume: Resume,
    user: UserProfile,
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
    job_domains = _infer_job_domains(job, list(job.job_skills or []))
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


def _extract_user_skill_set(resume: Resume) -> set[str]:
    alias_map, _ = load_skill_alias_map()
    skills_found: set[str] = set()

    profile = resume.parsed_profile or {}
    for sk in profile.get("extracted_skills", []) or []:
        if isinstance(sk, str) and sk.strip():
            canonical = alias_map.get(sk.strip().lower(), sk.strip())
            skills_found.add(canonical.lower())

    outbound_text = build_outbound_resume_text(resume.resume_chunks or [])
    for sk in extract_resume_skills(outbound_text):
        skills_found.add(sk.lower())
    return skills_found


def _compute_skill_match(
    job: Job,
    user_skills_lower: set[str],
    *,
    domain_relation: str = "unknown",
) -> tuple[float, list[str], list[str], list[str]]:
    alias_map, _ = load_skill_alias_map()
    job_skills: list[JobSkill] = list(job.job_skills or [])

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
    job: Job,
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
    job: Job,
    user: UserProfile,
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


def _evaluate_hard_gates(
    job: Job,
    user: UserProfile,
    resume: Resume,
) -> tuple[GateStatus, list[GateCheckItem], list[str]]:
    """Three-state hard qualification gate (`pass / fail / unknown`).

    Red Line:
    - ONLY when the JD requirement has `evidence.status == "verified"` (Tier 1/2)
      AND the user explicitly fails to meet it may a dimension be marked `"fail"`.
    - Anything with `needs_review`, `unverified`, or missing JD/user evidence is `"unknown"`.
    """
    extracted = job.extracted_payload or {}
    hr = extracted.get("hard_requirements") or {}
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
        if user.available_months is None:
            reason = "用户可实习月数未填写，待核验"
            unknown_reasons.append(reason)
            checks.append(
                GateCheckItem(
                    dimension="min_internship_months",
                    status="unknown",
                    job_requirement=str(months_raw),
                    user_value=None,
                    verification_status="verified",
                    reason=reason,
                )
            )
        elif user.available_months >= int(months_raw):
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
        active_embedding_model = str(
            getattr(self.embedding_provider, "model", None) or settings.embedding_model
        )
        active_reranker_model = (
            str(getattr(self.safe_reranker.provider, "model", None) or settings.reranker_model)
            if self.safe_reranker.provider is not None
            else "none"
        )

        # Compute deterministic cache key inputs BEFORE invoking any external APIs
        query_text = build_outbound_resume_text(resume.resume_chunks or [])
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

        rec_cache = get_rec_result_cache()
        rec_cache_key = (
            str(user.id),
            resume_content_hash,
            profile_fp,
            active_embedding_model,
            active_reranker_model,
            (req.city or "").strip().lower(),
            (req.category or "").strip().lower(),
            (req.source_platform or "").strip().lower(),
            (req.keyword or "").strip().lower(),
            req.published_within_days,
            corpus_version,
        )
        cached_pool = rec_cache.get(rec_cache_key)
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
            stmt = select(Job).where(Job.is_active.is_(True))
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

            eff_pub_expr = effective_published_at_expr()
            if req.published_within_days is not None:
                cutoff_utc = utc_cutoff_for_days(req.published_within_days)
                stmt = stmt.where(eff_pub_expr.is_not(None), eff_pub_expr >= cutoff_utc)

            stmt = (
                stmt.options(
                    selectinload(Job.source_links).selectinload(JobSourceLink.source),
                    selectinload(Job.job_skills),
                )
                .order_by(eff_pub_expr.desc().nullslast(), Job.created_at.desc())
            )
            candidate_jobs = list((await self.db.execute(stmt)).scalars().all())
            stage_timing["sql_filter_ms"] = int((time.perf_counter() - t1) * 1000)

            if not candidate_jobs:
                return None

            job_by_id: dict[str, Job] = {str(j.id): j for j in candidate_jobs}
            is_pg = _is_postgres_session(self.db)

            # ------------------------------------------------------------------
            # Stage 2: Dual-Channel Hybrid Recall (BM25 + lightweight 1024-d Vector) + RRF(k=60)
            # ------------------------------------------------------------------
            t2 = time.perf_counter()

            # Always ensure global active-corpus BM25 matches corpus_version
            # (NEVER build from a category/city-filtered subset!)
            bm25_cache_dir = DEFAULT_BM25_CACHE_DIR if is_pg else None
            await self.bm25_manager.ensure_fresh(
                self.db,
                corpus_version=corpus_version,
                cache_dir=bm25_cache_dir,
            )

            bm25_raw = (
                self.bm25_manager.current_index.search(
                    query_text, top_k=max(len(candidate_jobs), 50)
                )
                if self.bm25_manager.current_index is not None
                else []
            )
            bm25_filtered = [
                RankedDoc(doc_id=h.doc_id, score=h.score, rank=idx + 1)
                for idx, h in enumerate(bm25_raw)
                if h.doc_id in job_by_id
            ]

            # Layer 1 cache: resolve 1024-d resume query vector strictly within active_embedding_model space
            qvec_cache = get_query_vector_cache()
            qvec_key = (resume_content_hash, active_embedding_model)
            query_vec: np.ndarray | None = qvec_cache.get(qvec_key)
            if query_vec is None:
                resume_emb_row = (
                    await self.db.execute(
                        select(ResumeEmbedding).where(
                            ResumeEmbedding.resume_id == resume.id,
                            ResumeEmbedding.model_name == active_embedding_model,
                        )
                    )
                ).scalars().first()
                if resume_emb_row is not None:
                    query_vec = _parse_vector(resume_emb_row.embedding)
                    if query_vec is not None:
                        qvec_cache.set(qvec_key, query_vec)
                elif self.embedding_provider is not None and query_text:
                    if hasattr(self.embedding_provider, "embed_query"):
                        raw_vec = self.embedding_provider.embed_query(query_text)
                    else:
                        raw_vec = self.embedding_provider.embed_texts([query_text])[0]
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
            dense_sim_map: dict[str, float] = {}
            if query_vec is not None:
                if is_pg:
                    dist_expr = JobEmbedding.embedding.cosine_distance(query_vec.tolist())
                    sim_rows = (
                        await self.db.execute(
                            select(JobEmbedding.job_id, (1.0 - dist_expr).label("sim")).where(
                                JobEmbedding.model_name == active_embedding_model
                            )
                        )
                    ).all()
                    for jid_raw, sim_val in sim_rows:
                        jid_str = str(jid_raw)
                        if jid_str not in job_by_id:
                            continue
                        sim = max(0.0, min(1.0, float(sim_val or 0.0)))
                        if sim > dense_sim_map.get(jid_str, 0.0):
                            dense_sim_map[jid_str] = sim
                else:
                    emb_rows = (
                        await self.db.execute(
                            select(JobEmbedding.job_id, JobEmbedding.embedding).where(
                                JobEmbedding.model_name == active_embedding_model
                            )
                        )
                    ).all()
                    for jid_raw, raw_emb in emb_rows:
                        jid_str = str(jid_raw)
                        if jid_str not in job_by_id:
                            continue
                        sim = _cosine_similarity(query_vec, _parse_vector(raw_emb))
                        if sim > dense_sim_map.get(jid_str, 0.0):
                            dense_sim_map[jid_str] = sim

            dense_scored = sorted(dense_sim_map.items(), key=lambda x: -x[1])
            dense_hits = [
                RankedDoc(doc_id=jid, score=sim, rank=idx + 1)
                for idx, (jid, sim) in enumerate(dense_scored)
            ]

            rrf_hits = reciprocal_rank_fusion(
                bm25_filtered,
                dense_hits,
                k=60,
                top_k=len(candidate_jobs),
            )
            rrf_map: dict[str, float] = {h.doc_id: h.rrf_score for h in rrf_hits}
            ordered_ids = [h.doc_id for h in rrf_hits]
            for jid in job_by_id:
                if jid not in rrf_map:
                    rrf_map[jid] = 0.0
                    ordered_ids.append(jid)

            stage_timing["recall_rrf_ms"] = int((time.perf_counter() - t2) * 1000)

            # ------------------------------------------------------------------
            # Stage 3: Cross-Encoder Reranker on Top-N COMPACT truncated JD docs
            # (strictly capped at RERANKER_CANDIDATE_LIMIT, default 30)
            # ------------------------------------------------------------------
            t3 = time.perf_counter()
            reranker_limit = max(1, int(get_settings().reranker_candidate_limit))
            score_pool_ids = ordered_ids
            rerank_pool_size = min(len(score_pool_ids), reranker_limit)
            rerank_ids = score_pool_ids[:rerank_pool_size]
            pool_docs = [
                build_compact_reranker_doc(job_by_id[jid])
                for jid in rerank_ids
            ]

            rerank_outcome = await self.safe_reranker.rerank_or_fallback(
                query_text,
                pool_docs,
                top_n=rerank_pool_size,
            )
            stage_timing["rerank_ms"] = int((time.perf_counter() - t3) * 1000)

            rrf_norm = _normalize_scores_to_unit({jid: rrf_map[jid] for jid in score_pool_ids})
            if rerank_outcome.reranker_used and rerank_outcome.scores:
                raw_rerank = {
                    rerank_ids[sc.index]: sc.relevance_score
                    for sc in rerank_outcome.scores
                    if 0 <= sc.index < len(rerank_ids)
                }
                semantic_norm = _normalize_rerank_scores(raw_rerank)
                for jid in score_pool_ids:
                    semantic_norm.setdefault(jid, rrf_norm.get(jid, 0.0))
            else:
                semantic_norm = rrf_norm

            # ------------------------------------------------------------------
            # Stage 4: Single-Source Fusion Scoring + 3-State Gate + Full Pool Cache
            # (Hoist invariant resume/user computations ONCE outside loop!)
            # ------------------------------------------------------------------
            t4 = time.perf_counter()
            user_skills_lower = _extract_user_skill_set(resume)
            user_domains = _infer_user_domains(user, resume, user_skills_lower)
            target_cities_norm = [normalize_city(c) for c in (user.target_cities or []) if c]
            target_cats_raw = [str(c).strip().lower() for c in (user.target_categories or []) if c]
            target_cat_pairs = [(tc, _map_text_to_domain(tc)) for tc in target_cats_raw]

            primary_items: list[RecommendationItem] = []
            gated_out_items: list[RecommendationItem] = []
            tiebreak_map: dict[str, float] = {}

            for jid in score_pool_ids:
                job = job_by_id[jid]
                breakdown, matched_sk, miss_req, miss_pref = compute_job_match_breakdown(
                    job=job,
                    resume=resume,
                    user=user,
                    query_vec=query_vec,
                    precomputed_cosine=dense_sim_map.get(jid),
                    user_skills_lower=user_skills_lower,
                    user_domains=user_domains,
                    target_cities_norm=target_cities_norm,
                    target_cat_pairs=target_cat_pairs,
                    skip_orm_embeddings=True,
                    active_embedding_model=active_embedding_model,
                )
                match_score = breakdown.match_score
                tiebreak_map[jid] = semantic_norm.get(jid, 0.0)

                gate_status, gate_checks, unknown_reasons = _evaluate_hard_gates(
                    job, user, resume
                )

                platforms: list[str] = []
                for lnk in job.source_links or []:
                    if lnk.source and lnk.source.source_platform not in platforms:
                        platforms.append(lnk.source.source_platform)

                eff_pub = resolve_effective_published_at(job)
                pub_utc, days_since, is_stale = compute_staleness_fields(eff_pub)

                item = RecommendationItem(
                    job_id=job.id,
                    title=job.title,
                    company_name=job.company_name,
                    city=job.city,
                    category=job.category,
                    salary_raw=job.salary_raw,
                    source_platforms=platforms,
                    published_at=pub_utc,
                    days_since_published=days_since,
                    is_potentially_stale=is_stale,
                    match_score=match_score,
                    score_breakdown=breakdown,
                    gate_status=gate_status,
                    gate_checks=gate_checks,
                    unknown_reasons=unknown_reasons,
                    matched_skills=matched_sk,
                    missing_required_skills=miss_req,
                    missing_preferred_skills=miss_pref,
                )
                if gate_status == "fail":
                    gated_out_items.append(item)
                else:
                    primary_items.append(item)

            primary_items.sort(
                key=lambda x: (-x.match_score, -tiebreak_map.get(str(x.job_id), 0.0), str(x.job_id))
            )
            gated_out_items.sort(
                key=lambda x: (-x.match_score, -tiebreak_map.get(str(x.job_id), 0.0), str(x.job_id))
            )

            pool = CachedRecommendationPool(
                primary_items=primary_items,
                gated_out_items=gated_out_items,
                reranker_used=rerank_outcome.reranker_used,
                reranker_fallback=rerank_outcome.reranker_fallback,
                fallback_notice=rerank_outcome.fallback_notice,
            )
            # Layer 2 cache: never cache degraded reranker fallback results (timeout/429) for 30 min
            if not rerank_outcome.reranker_fallback:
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
