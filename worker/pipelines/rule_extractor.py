"""Deterministic all-major rule extractor with Tier-1/2 EvidenceVerifier anchoring.

Replaces empty `category=None` ingestion when running live batches without spending
LLM tokens on hundreds of postings. Strictly obeys the zero-hallucination rule:
every skill and hard requirement quote is sliced from immutable `description_chunks`
and verified by `EvidenceVerifier`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from worker.pipelines.evidence_verifier import EvidenceVerifier

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "config" / "skill_taxonomy.json"

_TAX_CACHE: dict[str, tuple[float | None, dict[str, Any]]] = {}

_DEGREE_RE = re.compile(
    r"(博士研究生|博士及以上|硕士研究生|硕士及以上|本科及以上|大专及以上|专科及以上|全日制本科|全日制硕士|本科|硕士|博士|大专|专科)"
)
_COHORT_RE = re.compile(r"(202[4-9]\s*届|2[4-9]\s*届)")
_INTERN_MONTHS_RE = re.compile(r"(?:实习|至少|不少于|持续)\s*(\d{1,2})\s*个月")
_SALARY_K_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[kK]\s*[-~至—]\s*(\d+(?:\.\d+)?)\s*[kK]")
_SALARY_YUAN_DAY_RE = re.compile(r"(\d{2,4})\s*[-~至—]?\s*(\d{2,4})?\s*元\s*/\s*天")
_SALARY_WAN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至—]\s*(\d+(?:\.\d+)?)\s*万")
_COMPANY_FROM_TITLE_RE = re.compile(
    r"^([^\s\[\]【】|｜\-—:：]{2,30}?(?:有限公司|集团|大学|学院|中学|小学|医院|研究院|研究所|银行|证券|基金|出版社|事务所|中心|局|厅))"
)
_BATCH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("暑期实习", re.compile(r"暑期实习")),
    ("日常实习", re.compile(r"日常实习")),
    ("实习", re.compile(r"实习生|实习岗位|寒假实习|实习")),
    ("春招", re.compile(r"春招|春季校园招聘|春季招聘")),
    ("秋招", re.compile(r"秋招|秋季校园招聘|秋季招聘")),
)
_PREFERRED_CTX_RE = re.compile(r"(优先|加分|更佳|者佳|熟悉者|了解即可)")
_SHORT_ASCII_SKILL_RE_CACHE: dict[str, re.Pattern[str]] = {}


def load_taxonomy_data(path: Path = DEFAULT_TAXONOMY_PATH) -> dict[str, Any]:
    key = str(path.resolve())
    mtime = path.stat().st_mtime if path.exists() else None
    cached = _TAX_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    if not path.exists():
        data: dict[str, Any] = {"categories": [], "skills": [], "domain_adjacency": {}}
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
    _TAX_CACHE[key] = (mtime, data)
    return data


def _find_term_span(text: str, term: str) -> tuple[int, int] | None:
    if not text or not term:
        return None
    # Short ASCII terms (Go, R, AI, TS, WB, AE, PR, PS, CAD, QA, QC, DD, IE, BD, HR)
    # require token boundaries to avoid false hits inside ordinary English words.
    is_ascii = all(ord(ch) < 128 for ch in term)
    if is_ascii and (len(term) <= 4 or term.isalpha()):
        pat = _SHORT_ASCII_SKILL_RE_CACHE.get(term)
        if pat is None:
            escaped = re.escape(term)
            pat = re.compile(
                rf"(?<![A-Za-z0-9_+#.]){escaped}(?![A-Za-z0-9_+#.])",
                re.IGNORECASE if len(term) >= 3 else 0,
            )
            _SHORT_ASCII_SKILL_RE_CACHE[term] = pat
        m = pat.search(text)
        return (m.start(), m.end()) if m else None
    low_pos = text.lower().find(term.lower())
    if low_pos == -1:
        return None
    return low_pos, low_pos + len(term)


def parse_salary_range_monthly(salary_raw: str | None) -> tuple[int | None, int | None]:
    if not salary_raw:
        return None, None
    s = salary_raw.strip()
    m_k = _SALARY_K_RE.search(s)
    if m_k:
        lo = int(float(m_k.group(1)) * 1000)
        hi = int(float(m_k.group(2)) * 1000)
        return (lo, hi) if hi >= lo else (hi, lo)
    m_d = _SALARY_YUAN_DAY_RE.search(s)
    if m_d:
        lo = int(m_d.group(1)) * 22
        hi = int(m_d.group(2) or m_d.group(1)) * 22
        return (lo, hi) if hi >= lo else (hi, lo)
    m_w = _SALARY_WAN_RE.search(s)
    if m_w:
        lo = int(float(m_w.group(1)) * 10000)
        hi = int(float(m_w.group(2)) * 10000)
        return (lo, hi) if hi >= lo else (hi, lo)
    return None, None


def classify_category_from_taxonomy(
    *,
    title: str,
    description_clean: str,
    raw_payload: Mapping[str, Any] | None = None,
    extracted_skill_domains: Sequence[str] = (),
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
) -> str:
    """Deterministically classify a posting into one of the 10 externalized categories."""
    tax = load_taxonomy_data(taxonomy_path)
    categories: list[dict[str, Any]] = list(tax.get("categories") or [])
    if not categories:
        return "general_management"

    raw_payload = raw_payload or {}
    # 1. Trust explicit platform job family FIRST (e.g. Meituan `jobFamily` / `jobFamilyGroup`)
    #    before falling back to `department` / `category_hint` so HR/Ops roles inside a product dept
    #    are NOT misclassified as `product_design`.
    for key in ("jobFamily", "jobFamilyGroup", "category_hint", "department"):
        val = str(raw_payload.get(key) or "").strip()
        if not val:
            continue
        for cat in categories:
            code = str(cat.get("code") or "")
            if code == "general_management":
                continue
            label = str(cat.get("label") or "")
            aliases = [str(a) for a in (cat.get("aliases") or [])]
            if any(hint and hint in val for hint in [label, *aliases]):
                return code

    # 2. Score all categories symmetrically using title, major metadata, body, and skill domains
    title_low = (title or "").lower()
    major_text = str(raw_payload.get("major") or "").lower()
    body_low = (description_clean or "")[:1200].lower()

    best_code = "general_management"
    best_score = 0.0
    domain_votes: dict[str, int] = {}
    for d in extracted_skill_domains:
        if d:
            domain_votes[d] = domain_votes.get(d, 0) + 1

    for cat in categories:
        code = str(cat.get("code") or "")
        if not code:
            continue
        score = 0.0
        for kw in cat.get("keywords") or []:
            kw_s = str(kw).strip().lower()
            if not kw_s:
                continue
            if kw_s in title_low:
                score += 4.0 if code != "general_management" else 1.2
            elif kw_s in body_low:
                score += 1.0 if code != "general_management" else 0.25
        if major_text:
            for mk in cat.get("major_keywords") or []:
                mk_s = str(mk).strip().lower()
                if mk_s and mk_s in major_text:
                    score += 2.5 if code != "general_management" else 0.4
        dom = str(cat.get("domain") or code)
        if code != "general_management":
            score += min(6.0, domain_votes.get(dom, 0) * 1.5)
        if score > best_score:
            best_score = score
            best_code = code

    if best_score < 1.0:
        return "general_management"
    return best_code


def _extract_company_from_title(title: str) -> str | None:
    cleaned = re.sub(r"^\[[^\]]+\]\s*", "", (title or "").strip())
    m = _COMPANY_FROM_TITLE_RE.match(cleaned)
    if m:
        val = m.group(1).strip()
        if 2 <= len(val) <= 30:
            return val
    return None


@dataclass(frozen=True, slots=True)
class RuleExtractionResult:
    company_name: str | None
    category: str
    recruitment_batch: str | None
    degree_requirement: str | None
    graduation_cohort: str | None
    salary_min: int | None
    salary_max: int | None
    skills: list[dict[str, Any]]
    extracted_payload: dict[str, Any]
    verified_count: int
    needs_review_count: int
    unverified_count: int


def extract_with_rules(
    *,
    title: str,
    description_clean: str,
    chunks: Sequence[Mapping[str, Any]],
    company_name: str | None = None,
    degree_requirement: str | None = None,
    salary_raw: str | None = None,
    raw_payload: Mapping[str, Any] | None = None,
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
) -> RuleExtractionResult:
    """Extract category, verified skills, and hard requirements deterministically."""
    tax = load_taxonomy_data(taxonomy_path)
    chunk_list = list(chunks)
    verifier = EvidenceVerifier()

    skills_out: list[dict[str, Any]] = []
    seen_canonical: set[str] = set()
    matched_domains: list[str] = []
    verified_count = 0
    needs_review_count = 0
    unverified_count = 0

    for ch in chunks:
        cid = str(ch["chunk_id"])
        text = str(ch["text"])
        if not text:
            continue
        for entry in tax.get("skills") or []:
            canonical = str(entry.get("canonical") or "").strip()
            if not canonical or canonical.lower() in seen_canonical:
                continue
            domain = str(entry.get("domain") or "")
            candidates = [canonical, *[str(a) for a in (entry.get("aliases") or []) if a]]
            found_span: tuple[int, int] | None = None
            for cand in candidates:
                found_span = _find_term_span(text, cand)
                if found_span is not None:
                    break
            if found_span is None:
                continue

            s_off, e_off = found_span
            quote = text[s_off:e_off]
            ev = verifier.verify_quote(chunk_list, cid, quote)
            if ev.status == "verified":
                verified_count += 1
            elif ev.status == "needs_review":
                needs_review_count += 1
            else:
                unverified_count += 1

            # Determine mandatory vs preferred from immediate sentence window
            win_start = max(0, s_off - 16)
            win_end = min(len(text), e_off + 20)
            req_type = (
                "preferred"
                if _PREFERRED_CTX_RE.search(text[win_start:win_end])
                else "mandatory"
            )
            seen_canonical.add(canonical.lower())
            if domain:
                matched_domains.append(domain)
            skills_out.append(
                {
                    "raw_skill_name": canonical,
                    "canonical_skill_name": canonical,
                    "requirement_type": req_type,
                    "evidence_quote": quote,
                    "chunk_id": cid,
                    "start_offset": ev.start_offset,
                    "end_offset": ev.end_offset,
                    "verification_status": ev.status,
                    "verification_tier": ev.tier,
                }
            )
            if len(skills_out) >= 15:
                break
        if len(skills_out) >= 15:
            break

    # Hard requirements (degree / graduation_cohort / min_internship_months)
    hr_payload: dict[str, Any] = {
        "degree": None,
        "graduation_cohort": None,
        "min_internship_months": None,
    }
    eff_degree = degree_requirement
    eff_cohort: str | None = None

    for ch in chunks:
        cid = str(ch["chunk_id"])
        text = str(ch["text"])
        if hr_payload["degree"] is None:
            m_deg = _DEGREE_RE.search(text)
            if m_deg:
                q = m_deg.group(1)
                ev = verifier.verify_quote(chunk_list, cid, q)
                if ev.status == "verified":
                    verified_count += 1
                hr_payload["degree"] = {
                    "raw_value": q,
                    "effective_value": q if ev.status == "verified" else None,
                    "source_chunk_id": cid,
                    "quote": q,
                    "evidence": {
                        "status": ev.status,
                        "method": ev.method,
                        "tier": ev.tier,
                        "chunk_id": ev.chunk_id,
                        "start_offset": ev.start_offset,
                        "end_offset": ev.end_offset,
                    },
                }
                if not eff_degree and ev.status == "verified":
                    eff_degree = q

        if hr_payload["graduation_cohort"] is None:
            m_coh = _COHORT_RE.search(text)
            if m_coh:
                q = m_coh.group(1)
                ev = verifier.verify_quote(chunk_list, cid, q)
                if ev.status == "verified":
                    verified_count += 1
                hr_payload["graduation_cohort"] = {
                    "raw_value": q,
                    "effective_value": q if ev.status == "verified" else None,
                    "source_chunk_id": cid,
                    "quote": q,
                    "evidence": {
                        "status": ev.status,
                        "method": ev.method,
                        "tier": ev.tier,
                        "chunk_id": ev.chunk_id,
                        "start_offset": ev.start_offset,
                        "end_offset": ev.end_offset,
                    },
                }
                if ev.status == "verified":
                    eff_cohort = q

        if hr_payload["min_internship_months"] is None:
            m_mon = _INTERN_MONTHS_RE.search(text)
            if m_mon:
                q = m_mon.group(0)
                months_val = int(m_mon.group(1))
                if 1 <= months_val <= 18:
                    ev = verifier.verify_quote(chunk_list, cid, q)
                    if ev.status == "verified":
                        verified_count += 1
                    hr_payload["min_internship_months"] = {
                        "raw_value": months_val,
                        "effective_value": months_val if ev.status == "verified" else None,
                        "source_chunk_id": cid,
                        "quote": q,
                        "evidence": {
                            "status": ev.status,
                            "method": ev.method,
                            "tier": ev.tier,
                            "chunk_id": ev.chunk_id,
                            "start_offset": ev.start_offset,
                            "end_offset": ev.end_offset,
                        },
                    }

    # Check title if cohort wasn't in body
    combined_title_body = f"{title}\n{description_clean[:800]}"
    recruitment_batch: str | None = None
    for b_label, b_re in _BATCH_PATTERNS:
        if b_re.search(combined_title_body):
            recruitment_batch = b_label
            break

    eff_company = company_name or _extract_company_from_title(title)
    category = classify_category_from_taxonomy(
        title=title,
        description_clean=description_clean,
        raw_payload=raw_payload,
        extracted_skill_domains=matched_domains,
        taxonomy_path=taxonomy_path,
    )
    sal_min, sal_max = parse_salary_range_monthly(salary_raw)

    return RuleExtractionResult(
        company_name=eff_company,
        category=category,
        recruitment_batch=recruitment_batch,
        degree_requirement=eff_degree,
        graduation_cohort=eff_cohort,
        salary_min=sal_min,
        salary_max=sal_max,
        skills=skills_out,
        extracted_payload={
            "extractor": "deterministic_rule_v2",
            "category": category,
            "hard_requirements": hr_payload,
        },
        verified_count=verified_count,
        needs_review_count=needs_review_count,
        unverified_count=unverified_count,
    )
