#!/usr/bin/env python3
"""Independent 3-model Embedding benchmark for RoleLens (ZERO production DB writes).

Compares:
  1. BAAI/bge-m3 (current baseline)
  2. Qwen/Qwen3-Embedding-0.6B (1024-d, official Instruct query prefix)
  3. Qwen/Qwen3-Embedding-8B (1024-d via explicit `dimensions=1024`, official Instruct prefix)

All vector caches, pooled labels, and metric outputs live strictly under `tmp/embedding_eval/`.
API key is read exclusively from process environment (`EVAL_EMBEDDING_API_KEY` or `EMBEDDING_API_KEY`).
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.core.config import get_settings  # noqa: E402
from backend.app.models.job import Job, JobEmbedding  # noqa: E402
from backend.app.models.resume import Resume  # noqa: E402
from backend.app.models.skill import JobSkill  # noqa: E402
from backend.app.models.user import UserProfile  # noqa: E402
from backend.app.services.embedding_client import (  # noqa: E402
    DimensionMismatchError,
    UnifiedEmbeddingClient,
    build_model_spec,
)
from backend.app.services.pii_sanitizer import build_outbound_resume_text  # noqa: E402
from backend.app.services.recommender import (  # noqa: E402
    _evaluate_hard_gates,
    _normalize_rerank_scores,
    _normalize_scores_to_unit,
    compute_job_match_breakdown,
)
from backend.app.services.reranker import SafeReranker, SiliconFlowRerankerProvider  # noqa: E402
from backend.app.services.retriever import (  # noqa: E402
    BM25JobIndex,
    InMemoryDenseRetriever,
    RankedDoc,
    reciprocal_rank_fusion,
)

SNAPSHOT_PATH = REPO_ROOT / "data" / "raw_samples" / "round2_live_snapshot.json"
EVAL_DIR = REPO_ROOT / "tmp" / "embedding_eval"
VECTORS_DIR = EVAL_DIR / "vectors"
LABELS_PATH = EVAL_DIR / "frozen_labels.json"
RERANK_CACHE_PATH = EVAL_DIR / "rerank_cache.json"
RESULTS_PATH = EVAL_DIR / "eval_results.json"

TARGET_MODELS = (
    "BAAI/bge-m3",
    "Qwen/Qwen3-Embedding-0.6B",
    "Qwen/Qwen3-Embedding-8B",
)

SYNTHETIC_RESUMES: list[dict[str, Any]] = [
    {
        "resume_id": "syn_cs",
        "label": "计算机科学与技术",
        "synthetic": True,
        "education_level": "本科",
        "graduation_cohort": "2027届",
        "target_categories": ["tech_rd"],
        "target_cities": ["重庆", "成都", "北京", "上海"],
        "target_job_types": ["intern", "fulltime"],
        "available_months": 4,
        "major": "计算机科学与技术",
        "skills": ["Python", "FastAPI", "PostgreSQL", "Docker", "LangGraph", "RAG", "PyTorch", "LLM"],
        "chunks": [
            {"chunk_id": "r1", "section": "education", "text": "西南大学 计算机科学与技术 本科 2027届 绩点 3.7/4.0"},
            {"chunk_id": "r2", "section": "skills", "text": "熟练掌握 Python、FastAPI、PostgreSQL、pgvector、Docker、Git 与 Linux；熟悉 PyTorch、LLM、RAG 与 LangGraph 智能体编排。"},
            {"chunk_id": "r3", "section": "projects", "text": "高校实习推荐系统：独立负责后端 API、混合检索与大模型结构化抽取状态机研发，实现原文证据精确核验。"},
            {"chunk_id": "r4", "section": "internships", "text": "后端开发实习生（3个月）：参与 Python 微服务性能优化与数据库索引调优，目标求职方向为后端研发、AI 应用开发或算法工程实习/校招。"},
        ],
    },
    {
        "resume_id": "syn_fin",
        "label": "金融学/财务管理",
        "synthetic": True,
        "education_level": "本科",
        "graduation_cohort": "2027届",
        "target_categories": ["finance_accounting"],
        "target_cities": ["重庆", "北京", "上海", "深圳"],
        "target_job_types": ["intern", "fulltime"],
        "available_months": 4,
        "major": "财务管理",
        "skills": ["CPA", "财务分析", "审计", "税务筹划", "估值建模", "Wind", "ERP", "Office办公"],
        "chunks": [
            {"chunk_id": "r1", "section": "education", "text": "西南大学 财务管理（辅修金融学） 本科 2027届 绩点 3.8/4.0 已通过 CPA 会计与审计科目"},
            {"chunk_id": "r2", "section": "skills", "text": "熟练使用 Excel、Wind、ERP（用友/金蝶）；熟悉财务分析、三大报表解读、合并报表、审计底稿编制、税务筹划与 DCF 估值建模。"},
            {"chunk_id": "r3", "section": "internships", "text": "会计师事务所审计实习生（3个月）：参与制造业企业年报审计，完成货币资金与应收账款函证及底稿核对。"},
            {"chunk_id": "r4", "section": "projects", "text": "企业财务风险分析报告：使用 Wind 数据对比同行营运能力与现金流健康度，目标方向为财务分析、审计、金融投研或银行风控。"},
        ],
    },
    {
        "resume_id": "syn_ops",
        "label": "市场营销/运营管理",
        "synthetic": True,
        "education_level": "本科",
        "graduation_cohort": "2027届",
        "target_categories": ["ops_marketing"],
        "target_cities": ["重庆", "上海", "北京", "杭州"],
        "target_job_types": ["intern", "fulltime"],
        "available_months": 4,
        "major": "市场营销",
        "skills": ["用户增长", "新媒体运营", "社群运营", "活动策划", "信息流投放", "品牌公关", "数据分析指标"],
        "chunks": [
            {"chunk_id": "r1", "section": "education", "text": "西南大学 市场营销 本科 2027届 绩点 3.6/4.0"},
            {"chunk_id": "r2", "section": "skills", "text": "擅长用户增长、新媒体运营（公众号/小红书/抖音）、私域社群运营、活动策划、品牌公关与信息流投放 ROI 复盘，熟悉漏斗分析与留存分析。"},
            {"chunk_id": "r3", "section": "internships", "text": "互联网公司内容与用户运营实习生（4个月）：独立运营 10+ 校园社群，策划裂变拉新活动带来新增注册用户 6000+，提升次月留存率。"},
            {"chunk_id": "r4", "section": "projects", "text": "新消费品牌校园推广案：完成竞品调研、广告投放物料测试与转化看板搭建，目标方向为运营、增长、市场营销或品牌策划。"},
        ],
    },
    {
        "resume_id": "syn_edu",
        "label": "教育学/数学师范",
        "synthetic": True,
        "education_level": "本科",
        "graduation_cohort": "2027届",
        "target_categories": ["education_research"],
        "target_cities": ["重庆", "成都", "昆明", "全国"],
        "target_job_types": ["fulltime"],
        "available_months": 6,
        "major": "数学与应用数学（师范）",
        "skills": ["教师资格证", "普通话二级甲等", "教学设计", "课堂管理", "课程研发"],
        "chunks": [
            {"chunk_id": "r1", "section": "education", "text": "西南大学 数学与应用数学（公费师范） 本科 2027届 持有高中数学教师资格证、普通话二级甲等证书。"},
            {"chunk_id": "r2", "section": "skills", "text": "熟练开展中学数学教学设计、教案撰写、说课微课制作、课件设计、课堂管理、班级管理与课程研发，具备良好家校沟通能力。"},
            {"chunk_id": "r3", "section": "internships", "text": "重点中学教育实习（4个月）：担任高一年级数学实习教师及副班主任，累计独立授课 28 节并负责作业批改与学情辅导。"},
            {"chunk_id": "r4", "section": "awards", "text": "校级师范生教学技能大赛一等奖，目标求职方向为中小学数学教师、学科教研或课程研发全职岗位。"},
        ],
    },
]

_DEGREE_HIGH_RE = re.compile(r"(仅限博士|博士研究生|博士学历|须具有博士|硕士及以上|研究生及以上|硕士研究生)")


def _build_job_doc_text(rec: dict[str, Any]) -> str:
    return f"{rec.get('title') or ''}\n{rec.get('description_clean') or ''}".strip()[:2000]


def _build_resume_query_text(res: dict[str, Any]) -> str:
    return build_outbound_resume_text(res["chunks"]).strip()


def _load_jobs() -> tuple[list[dict[str, Any]], list[str]]:
    raw = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    records: list[dict[str, Any]] = list(raw["records"])
    for idx, rec in enumerate(records):
        rec["_eval_id"] = f"{rec['source_platform']}:{rec['external_job_id']}"
        rec["_idx"] = idx
    doc_texts = [_build_job_doc_text(r) for r in records]
    return records, doc_texts


def _to_orm_job(rec: dict[str, Any]) -> Job:
    jid = uuid.uuid5(uuid.NAMESPACE_URL, rec["_eval_id"])
    j = Job(
        id=jid,
        title=rec["title"],
        company_name=rec.get("company_name"),
        city=rec.get("city"),
        category=rec.get("category"),
        source_type=rec.get("source_type") or "single_job",
        extraction_status=rec.get("extraction_status") or "extracted",
        degree_requirement=rec.get("degree_requirement"),
        graduation_cohort=rec.get("graduation_cohort"),
        salary_raw=rec.get("salary_raw"),
        salary_min=rec.get("salary_min"),
        salary_max=rec.get("salary_max"),
        description_clean=rec.get("description_clean") or "",
        description_chunks=rec.get("description_chunks") or [],
        extracted_payload=rec.get("extracted_payload") or {},
        is_active=True,
    )
    j.job_skills = [
        JobSkill(
            job_id=jid,
            raw_skill_name=sk["raw_skill_name"],
            requirement_type=sk.get("requirement_type", "mandatory"),
            is_required=(sk.get("requirement_type") == "mandatory"),
            verification_status=sk.get("verification_status", "verified"),
            verification_tier=sk.get("verification_tier", 1),
        )
        for sk in (rec.get("skills") or [])
    ]
    j.embeddings = []
    return j


def _to_orm_user_resume(res: dict[str, Any]) -> tuple[UserProfile, Resume]:
    uid = uuid.uuid5(uuid.NAMESPACE_URL, f"user:{res['resume_id']}")
    rid = uuid.uuid5(uuid.NAMESPACE_URL, f"resume:{res['resume_id']}")
    u = UserProfile(
        id=uid,
        username=res["resume_id"],
        education_level=res["education_level"],
        graduation_cohort=res["graduation_cohort"],
        target_categories=res["target_categories"],
        target_cities=res["target_cities"],
        target_job_types=res["target_job_types"],
        available_months=res["available_months"],
    )
    r = Resume(
        id=rid,
        user_id=uid,
        file_name=f"{res['resume_id']}.pdf",
        file_type="pdf",
        file_hash=res["resume_id"],
        major=res["major"],
        graduation_cohort=res["graduation_cohort"],
        resume_chunks=res["chunks"],
        parsed_profile={"extracted_skills": res["skills"]},
    )
    r.embeddings = []
    return u, r


def _embed_model(
    model_name: str,
    api_key: str,
    base_url: str,
    doc_texts: list[str],
    query_texts: list[str],
    *,
    repeats: int = 3,
    force: bool = False,
) -> dict[str, Any]:
    spec = build_model_spec(model_name)
    out_dir = VECTORS_DIR / spec.slug
    doc_path = out_dir / "doc_vecs.npy"
    q_path = out_dir / "query_vecs.npy"
    meta_path = out_dir / "metrics.json"

    if not force and doc_path.exists() and q_path.exists() and meta_path.exists():
        print(f"[CACHE] Reusing vectors for {model_name} from {out_dir}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return {
            "spec": spec,
            "doc_vecs": np.load(doc_path),
            "query_vecs": np.load(q_path),
            "metrics": meta,
            "status": "ok",
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    client = UnifiedEmbeddingClient.from_spec(
        spec,
        api_key=api_key,
        base_url=base_url,
        timeout_seconds=45.0,
        max_retries=3,
        retry_base_seconds=1.5,
        batch_size=16,
    )

    print(f"[EMBED] {model_name} (send_dimensions={spec.send_dimensions}, instruct={bool(spec.query_instruction)}) ...")
    t_all = time.perf_counter()
    try:
        doc_vecs_list = client.embed_documents(doc_texts)
        doc_vecs = np.asarray(doc_vecs_list, dtype=np.float32)

        q_vecs_list: list[list[float]] = []
        for qi, qt in enumerate(query_texts):
            last_vec: list[float] = []
            for _ in range(repeats):
                last_vec = client.embed_query(qt)
            q_vecs_list.append(last_vec)
            print(f"    query {qi + 1}/{len(query_texts)} embedded ({repeats} repeats)")
        query_vecs = np.asarray(q_vecs_list, dtype=np.float32)
    except DimensionMismatchError as exc:
        print(f"[SKIP] {model_name} dimension mismatch: {exc}", file=sys.stderr)
        return {"spec": spec, "status": "skipped_dim_mismatch", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] {model_name} error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {"spec": spec, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}

    wall_s = round(time.perf_counter() - t_all, 2)
    summary = client.metrics.summarize()
    total_tok = summary["total_tokens"]
    est_cost_rmb = round((total_tok / 1_000_000.0) * spec.price_per_m_tokens_rmb, 6)
    meta = {
        "model_name": model_name,
        "slug": spec.slug,
        "vector_dim": int(doc_vecs.shape[1]),
        "num_docs": int(doc_vecs.shape[0]),
        "num_queries": int(query_vecs.shape[0]),
        "send_dimensions": spec.send_dimensions,
        "query_instruction": spec.query_instruction,
        "wall_time_s": wall_s,
        "price_per_m_tokens_rmb": spec.price_per_m_tokens_rmb,
        "pricing_note": spec.pricing_note,
        "estimated_cost_rmb": est_cost_rmb,
        **summary,
    }
    np.save(doc_path, doc_vecs)
    np.save(q_path, query_vecs)
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[DONE] {model_name}: dim={meta['vector_dim']} tokens={total_tok} "
        f"batch_p50={meta['batch_p50_ms']}ms single_p50={meta['single_p50_ms']}ms "
        f"retries={meta['retries']} wall={wall_s}s cost=¥{est_cost_rmb:.6f}"
    )
    return {
        "spec": spec,
        "doc_vecs": doc_vecs,
        "query_vecs": query_vecs,
        "metrics": meta,
        "status": "ok",
    }


def _dense_rank(doc_vecs: np.ndarray, q_vec: np.ndarray, eval_ids: list[str], top_k: int) -> list[RankedDoc]:
    d_norm = np.linalg.norm(doc_vecs, axis=1, keepdims=True)
    d_norm = np.where(d_norm == 0, 1.0, d_norm)
    qn = float(np.linalg.norm(q_vec)) or 1.0
    sims = (doc_vecs / d_norm) @ (q_vec / qn)
    order = np.argsort(-sims)[: min(top_k, len(eval_ids))]
    return [RankedDoc(doc_id=eval_ids[int(i)], score=float(sims[int(i)]), rank=pos + 1) for pos, i in enumerate(order)]


def _label_candidate_pool(
    resumes: list[dict[str, Any]],
    job_by_eval_id: dict[str, dict[str, Any]],
    pools_by_resume: dict[str, list[str]],
    *,
    force: bool = False,
) -> dict[str, Any]:
    if not force and LABELS_PATH.exists():
        print(f"[CACHE] Reusing frozen labels from {LABELS_PATH}")
        return json.loads(LABELS_PATH.read_text(encoding="utf-8"))

    settings = get_settings()
    if not settings.llm_api_key or "your_" in settings.llm_api_key:
        raise RuntimeError("LLM_API_KEY required in .env to generate initial pooled labels.")

    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }

    labels_out: dict[str, dict[str, dict[str, Any]]] = {}
    audit_overrides = 0
    total_pairs = 0

    with httpx.Client(timeout=90.0) as client:
        for res in resumes:
            rid = res["resume_id"]
            cand_ids = pools_by_resume[rid]
            print(f"[LABEL] {res['label']} ({rid}): {len(cand_ids)} unique pooled candidates ...")
            labels_out[rid] = {}

            res_summary = (
                f"专业：{res['major']} | 学历：{res['education_level']} | 届别：{res['graduation_cohort']}\n"
                f"求职意向：{res['target_categories']} | 偏好类型：{res['target_job_types']} | 期望城市：{res['target_cities']}\n"
                f"核心技能：{', '.join(res['skills'])}"
            )

            batch_size = 18
            for start in range(0, len(cand_ids), batch_size):
                batch_ids = cand_ids[start : start + batch_size]
                items_payload = []
                for idx, eid in enumerate(batch_ids):
                    rec = job_by_eval_id[eid]
                    items_payload.append(
                        {
                            "idx": idx,
                            "title": rec["title"],
                            "company": rec.get("company_name") or "",
                            "category": rec.get("category") or "",
                            "city": rec.get("city") or "",
                            "degree": rec.get("degree_requirement") or "",
                            "type": rec.get("employment_type") or "",
                            "snippet": (rec.get("description_clean") or "")[:240],
                        }
                    )

                sys_prompt = (
                    "你是严格的高校校招与实习相关性标注专家。请为候选简历与每条岗位打三级相关性标签：\n"
                    "- 2 = 高度匹配（专业方向、核心职责、学历及校招/实习属性均高度契合）\n"
                    "- 1 = 部分相关（邻近专业方向，或综合管培/不限专业岗，或方向相近但职责/城市/类型有明显差距）\n"
                    "- 0 = 不相关或硬条件不符（明显跨专业，或明确要求硕士/博士及以上而候选人是本科，或明确要求多年社招经验）\n"
                    "同时标注：\n"
                    "- hard_mismatch (bool): 若学历要求明确高于本科（硕士/博士及以上）或明确仅限社招经验，则为 true\n"
                    "- cross_domain (bool): 若岗位核心方向与候选人专业方向明显跨行无关（且非综合管培/不限专业），则为 true\n"
                    "仅返回严格 JSON 对象：{\"items\": [{\"idx\": 0, \"label\": 0|1|2, \"hard_mismatch\": bool, \"cross_domain\": bool, \"reason\": \"简短中文理由\"}]}"
                )
                user_prompt = (
                    f"【候选人简历摘要】\n{res_summary}\n\n"
                    f"【待标注岗位列表】\n{json.dumps(items_payload, ensure_ascii=False)}"
                )

                payload = {
                    "model": settings.llm_model_default or settings.llm_model,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.0,
                    "response_format": {"type": "json_object"},
                }
                if "qwen" in str(payload["model"]).lower():
                    payload["extra_body"] = {"enable_thinking": False}

                parsed: list[dict[str, Any]] = []
                for attempt in range(3):
                    try:
                        # Remove extra_body wrapper for direct HTTP JSON
                        req_body = dict(payload)
                        if "extra_body" in req_body:
                            eb = req_body.pop("extra_body")
                            req_body.update(eb)
                        resp = client.post(url, headers=headers, json=req_body)
                        if resp.status_code != 200:
                            # Fallback without enable_thinking / response_format if unsupported
                            req_body.pop("enable_thinking", None)
                            resp = client.post(url, headers=headers, json=req_body)
                        resp.raise_for_status()
                        content = resp.json()["choices"][0]["message"]["content"]
                        # Strip markdown fences if any
                        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
                        parsed = list(json.loads(content).get("items") or [])
                        break
                    except Exception as exc:  # noqa: BLE001
                        if attempt == 2:
                            raise RuntimeError(f"LLM labeling failed on {rid} batch {start}: {exc}") from exc
                        time.sleep(2.0 * (attempt + 1))

                by_idx = {int(x["idx"]): x for x in parsed if "idx" in x}
                for idx, eid in enumerate(batch_ids):
                    rec = job_by_eval_id[eid]
                    raw_lbl = by_idx.get(idx) or {}
                    lbl = int(raw_lbl.get("label", 0))
                    if lbl not in (0, 1, 2):
                        lbl = 0
                    hard_mm = bool(raw_lbl.get("hard_mismatch", False))
                    cross_dom = bool(raw_lbl.get("cross_domain", False))
                    reason = str(raw_lbl.get("reason") or "")

                    # Deterministic consistency audit: undergrad vs explicit master/PhD requirement
                    deg_txt = f"{rec.get('degree_requirement') or ''} {rec.get('title') or ''}"
                    if res["education_level"] == "本科" and _DEGREE_HIGH_RE.search(deg_txt):
                        if not hard_mm or lbl == 2:
                            audit_overrides += 1
                            hard_mm = True
                            lbl = 0
                            reason = f"[规则复核] 学历硬门槛不符({rec.get('degree_requirement') or '硕博'})；原:{reason}"

                    labels_out[rid][eid] = {
                        "label": lbl,
                        "hard_mismatch": hard_mm,
                        "cross_domain": cross_dom,
                        "reason": reason[:120],
                    }
                    total_pairs += 1

    dist_all = Counter()
    dist_by_res: dict[str, dict[str, int]] = {}
    for rid, mp in labels_out.items():
        c = Counter(str(v["label"]) for v in mp.values())
        dist_by_res[rid] = dict(sorted(c.items()))
        dist_all.update(c)

    frozen = {
        "schema_version": "1.0",
        "method": f"pooled_union_top30(3_models+bm25)_llm_init({settings.llm_model_default or settings.llm_model})_deterministic_degree_audit",
        "total_pairs": total_pairs,
        "audit_overrides": audit_overrides,
        "distribution_overall": dict(sorted(dist_all.items())),
        "distribution_by_resume": dist_by_res,
        "labels": labels_out,
    }
    LABELS_PATH.write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[FROZEN] Saved {total_pairs} labels -> {LABELS_PATH} (overrides={audit_overrides}, dist={frozen['distribution_overall']})")
    return frozen


def _dcg_at_k(rels: list[int], k: int) -> float:
    return sum((2 ** r - 1) / math.log2(i + 2) for i, r in enumerate(rels[:k]) if r > 0)


def _compute_metrics(
    ranked_ids: list[str],
    label_map: dict[str, dict[str, Any]],
) -> dict[str, float]:
    rels = [int((label_map.get(jid) or {}).get("label", 0)) for jid in ranked_ids]
    all_rels_sorted = sorted((int(v["label"]) for v in label_map.values()), reverse=True)
    idcg10 = _dcg_at_k(all_rels_sorted, 10) or 1.0

    pos_ge1 = sum(1 for v in label_map.values() if int(v["label"]) >= 1) or 1
    pos_eq2 = sum(1 for v in label_map.values() if int(v["label"]) == 2)

    def _rec(k: int, min_rel: int) -> float:
        denom = pos_ge1 if min_rel == 1 else max(1, pos_eq2)
        if min_rel == 2 and pos_eq2 == 0:
            return 0.0
        hits = sum(1 for r in rels[:k] if r >= min_rel)
        return round(hits / denom, 4)

    def _mrr(k: int, min_rel: int) -> float:
        for i, r in enumerate(rels[:k]):
            if r >= min_rel:
                return round(1.0 / (i + 1), 4)
        return 0.0

    top10_ids = ranked_ids[:10]
    hard_mm_rate = (
        round(
            sum(1 for jid in top10_ids if (label_map.get(jid) or {}).get("hard_mismatch")) / max(1, len(top10_ids)),
            4,
        )
    )
    cross_dom_rate = (
        round(
            sum(1 for jid in top10_ids if (label_map.get(jid) or {}).get("cross_domain")) / max(1, len(top10_ids)),
            4,
        )
    )

    return {
        "recall@10": _rec(10, 1),
        "recall@20": _rec(20, 1),
        "recall@50": _rec(50, 1),
        "strict_recall@10": _rec(10, 2),
        "strict_recall@20": _rec(20, 2),
        "mrr@10": _mrr(10, 2),
        "mrr_ge1@10": _mrr(10, 1),
        "ndcg@10": round(_dcg_at_k(rels, 10) / idcg10, 4),
        "hard_mismatch@10": hard_mm_rate,
        "cross_domain@10": cross_dom_rate,
    }


def _avg_metrics(items: list[dict[str, float]]) -> dict[str, float]:
    keys = list(items[0].keys())
    return {k: round(sum(it[k] for it in items) / len(items), 4) for k in keys}


def _cosine_diagnostics(
    doc_vecs: np.ndarray,
    query_vecs: np.ndarray,
    eval_ids: list[str],
    resumes: list[dict[str, Any]],
    labels: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    d_norm = np.linalg.norm(doc_vecs, axis=1, keepdims=True)
    d_norm = np.where(d_norm == 0, 1.0, d_norm)
    dn = doc_vecs / d_norm
    id_to_i = {eid: i for i, eid in enumerate(eval_ids)}
    pos_sims: list[float] = []
    neg_sims: list[float] = []
    for qi, res in enumerate(resumes):
        qv = query_vecs[qi] / (float(np.linalg.norm(query_vecs[qi])) or 1.0)
        sims = dn @ qv
        for eid, info in labels[res["resume_id"]].items():
            idx = id_to_i.get(eid)
            if idx is None:
                continue
            if int(info["label"]) == 2:
                pos_sims.append(float(sims[idx]))
            elif int(info["label"]) == 0:
                neg_sims.append(float(sims[idx]))

    p_mean = float(np.mean(pos_sims)) if pos_sims else 0.0
    n_mean = float(np.mean(neg_sims)) if neg_sims else 0.0
    return {
        "pos_count": len(pos_sims),
        "neg_count": len(neg_sims),
        "pos_mean": round(p_mean, 4),
        "pos_p50": round(float(np.median(pos_sims)), 4) if pos_sims else 0.0,
        "neg_mean": round(n_mean, 4),
        "neg_p50": round(float(np.median(neg_sims)), 4) if neg_sims else 0.0,
        "margin": round(p_mean - n_mean, 4),
    }


async def _run_reranker_cached(
    rerank_provider: SiliconFlowRerankerProvider,
    cache: dict[str, float],
    rid: str,
    query_text: str,
    pool_ids: list[str],
    job_by_eval_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, float], bool, int]:
    missing_ids = [jid for jid in pool_ids if f"{rid}::{jid}" not in cache]
    elapsed_ms = 0
    fallback_used = False
    if missing_ids:
        docs = [
            f"{job_by_eval_id[jid]['title']}\n{(job_by_eval_id[jid].get('description_clean') or '')[:1200]}"
            for jid in missing_ids
        ]
        safe = SafeReranker(rerank_provider)
        t0 = time.perf_counter()
        outcome = await safe.rerank_or_fallback(query_text, docs, top_n=len(docs))
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        if outcome.reranker_used and outcome.scores:
            for sc in outcome.scores:
                if 0 <= sc.index < len(missing_ids):
                    cache[f"{rid}::{missing_ids[sc.index]}"] = float(sc.relevance_score)
        else:
            fallback_used = True
    out = {jid: cache[f"{rid}::{jid}"] for jid in pool_ids if f"{rid}::{jid}" in cache}
    return out, fallback_used, elapsed_ms


def main() -> int:
    api_key = os.environ.get("EVAL_EMBEDDING_API_KEY") or os.environ.get("EMBEDDING_API_KEY") or ""
    base_url = os.environ.get("EVAL_EMBEDDING_BASE_URL") or "https://api.siliconflow.cn/v1"
    if not api_key or "your_" in api_key:
        print("Error: EVAL_EMBEDDING_API_KEY (or EMBEDDING_API_KEY) env var is required.", file=sys.stderr)
        return 2

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    VECTORS_DIR.mkdir(parents=True, exist_ok=True)

    records, doc_texts = _load_jobs()
    eval_ids = [r["_eval_id"] for r in records]
    job_by_eval_id = {r["_eval_id"]: r for r in records}
    orm_jobs = {r["_eval_id"]: _to_orm_job(r) for r in records}

    query_texts = [_build_resume_query_text(r) for r in SYNTHETIC_RESUMES]

    # Save dataset meta snapshot
    (EVAL_DIR / "dataset_meta.json").write_text(
        json.dumps(
            {
                "num_jobs": len(records),
                "category_distribution": dict(Counter(r.get("category") or "none" for r in records)),
                "source_distribution": dict(Counter(r["source_platform"] for r in records)),
                "num_resumes": len(SYNTHETIC_RESUMES),
                "resumes": [
                    {k: v for k, v in r.items() if k != "chunks"}
                    for r in SYNTHETIC_RESUMES
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # 1. Embed all 3 models into isolated directories
    model_runs: dict[str, dict[str, Any]] = {}
    for m_name in TARGET_MODELS:
        run = _embed_model(m_name, api_key, base_url, doc_texts, query_texts, repeats=3)
        model_runs[m_name] = run

    active_models = [m for m in TARGET_MODELS if model_runs[m]["status"] == "ok"]
    if not active_models:
        print("No models completed successfully.", file=sys.stderr)
        return 1

    # 2. Build fixed BM25 index (identical across all models)
    bm25 = BM25JobIndex()
    bm25.build(list(zip(eval_ids, doc_texts)), version="eval_v1")
    bm25_hits_by_res: dict[str, list[RankedDoc]] = {
        res["resume_id"]: bm25.search(query_texts[qi], top_k=50)
        for qi, res in enumerate(SYNTHETIC_RESUMES)
    }

    # 3. Unified candidate pool per resume (union of Top-30 across all active models + BM25 Top-30)
    pools_by_resume: dict[str, list[str]] = {}
    dense_hits_by_model: dict[str, dict[str, list[RankedDoc]]] = {}
    for m_name in active_models:
        dv = model_runs[m_name]["doc_vecs"]
        qv = model_runs[m_name]["query_vecs"]
        dense_hits_by_model[m_name] = {
            res["resume_id"]: _dense_rank(dv, qv[qi], eval_ids, top_k=50)
            for qi, res in enumerate(SYNTHETIC_RESUMES)
        }

    for res in SYNTHETIC_RESUMES:
        rid = res["resume_id"]
        pool: set[str] = {h.doc_id for h in bm25_hits_by_res[rid][:30]}
        for m_name in active_models:
            pool.update(h.doc_id for h in dense_hits_by_model[m_name][rid][:30])
        pools_by_resume[rid] = sorted(pool)

    # 4. Generate & freeze unified 3-level relevance labels
    frozen = _label_candidate_pool(SYNTHETIC_RESUMES, job_by_eval_id, pools_by_resume)
    labels_all = frozen["labels"]

    # 5. Evaluate Layer 1 (Pure Dense), Layer 2 (Hybrid BM25+RRF Top 50), Layer 3 (Full Pipeline + fixed Reranker)
    rerank_cache: dict[str, float] = {}
    if RERANK_CACHE_PATH.exists():
        rerank_cache = json.loads(RERANK_CACHE_PATH.read_text(encoding="utf-8"))
    rerank_provider = SiliconFlowRerankerProvider(
        api_key=api_key,
        base_url=base_url,
        model="BAAI/bge-reranker-v2-m3",
        timeout_seconds=25.0,
    )

    bm25_baseline_metrics = {
        res["resume_id"]: _compute_metrics(
            [h.doc_id for h in bm25_hits_by_res[res["resume_id"]][:50]],
            labels_all[res["resume_id"]],
        )
        for res in SYNTHETIC_RESUMES
    }

    report_models: dict[str, Any] = {}
    rerank_stats = {"requests_ms": [], "fallback_count": 0}

    for m_name in active_models:
        dv = model_runs[m_name]["doc_vecs"]
        qv = model_runs[m_name]["query_vecs"]
        id_to_i = {eid: i for i, eid in enumerate(eval_ids)}

        l1_by_res: dict[str, dict[str, float]] = {}
        l2_by_res: dict[str, dict[str, float]] = {}
        l3_by_res: dict[str, dict[str, float]] = {}

        for qi, res in enumerate(SYNTHETIC_RESUMES):
            rid = res["resume_id"]
            lmap = labels_all[rid]
            d_hits = dense_hits_by_model[m_name][rid]
            b_hits = bm25_hits_by_res[rid]

            # Layer 1: Pure Dense
            l1_by_res[rid] = _compute_metrics([h.doc_id for h in d_hits], lmap)

            # Layer 2: Hybrid BM25 + Dense + RRF (k=60), Top 50
            rrf_hits = reciprocal_rank_fusion(b_hits, d_hits, k=60, top_k=50)
            pool_ids = [h.doc_id for h in rrf_hits]
            l2_by_res[rid] = _compute_metrics(pool_ids, lmap)

            # Layer 3: Full Pipeline (Hybrid Top 50 + fixed BGE-Reranker-v2-m3 + Domain Matrix + Hard Gate)
            rr_scores, fb, rr_ms = asyncio.run(
                _run_reranker_cached(
                    rerank_provider,
                    rerank_cache,
                    rid,
                    query_texts[qi],
                    pool_ids,
                    job_by_eval_id,
                )
            )
            if rr_ms > 0:
                rerank_stats["requests_ms"].append(rr_ms)
            if fb:
                rerank_stats["fallback_count"] += 1

            rrf_norm = _normalize_scores_to_unit({h.doc_id: h.rrf_score for h in rrf_hits})
            if rr_scores:
                sem_norm = _normalize_rerank_scores(rr_scores)
                for pid in pool_ids:
                    sem_norm.setdefault(pid, rrf_norm.get(pid, 0.0))
            else:
                sem_norm = rrf_norm

            user_obj, resume_obj = _to_orm_user_resume(res)
            scored_primary: list[tuple[float, float, str]] = []
            for pid in pool_ids:
                orm_job = orm_jobs[pid]
                orm_job.embeddings = [
                    JobEmbedding(
                        job_id=orm_job.id,
                        embedding_type="full",
                        chunk_id="full",
                        chunk_text="",
                        model_name=m_name,
                        embedding=dv[id_to_i[pid]].tolist(),
                    )
                ]
                bd, _, _, _ = compute_job_match_breakdown(
                    job=orm_job,
                    resume=resume_obj,
                    user=user_obj,
                    query_vec=qv[qi],
                )
                gate_status, _, _ = _evaluate_hard_gates(orm_job, user_obj, resume_obj)
                if gate_status == "fail":
                    continue
                scored_primary.append((bd.match_score, sem_norm.get(pid, 0.0), pid))
            scored_primary.sort(key=lambda x: (-x[0], -x[1], x[2]))
            l3_ranked = [x[2] for x in scored_primary]
            l3_by_res[rid] = _compute_metrics(l3_ranked, lmap)

        cos_diag = _cosine_diagnostics(dv, qv, eval_ids, SYNTHETIC_RESUMES, labels_all)
        report_models[m_name] = {
            "metrics": model_runs[m_name]["metrics"],
            "cosine_diagnostics": cos_diag,
            "layer1_dense": {
                "overall": _avg_metrics(list(l1_by_res.values())),
                "by_resume": l1_by_res,
            },
            "layer2_hybrid_rrf": {
                "overall": _avg_metrics(list(l2_by_res.values())),
                "by_resume": l2_by_res,
            },
            "layer3_full_pipeline": {
                "overall": _avg_metrics(list(l3_by_res.values())),
                "by_resume": l3_by_res,
            },
        }

    RERANK_CACHE_PATH.write_text(json.dumps(rerank_cache, ensure_ascii=False), encoding="utf-8")

    skipped_models = {
        m: {"status": model_runs[m]["status"], "error": model_runs[m].get("error")}
        for m in TARGET_MODELS
        if m not in active_models
    }

    final_out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "dataset": {
            "num_jobs": len(records),
            "num_resumes": len(SYNTHETIC_RESUMES),
            "pool_sizes": {k: len(v) for k, v in pools_by_resume.items()},
            "label_distribution": frozen["distribution_overall"],
            "label_distribution_by_resume": frozen["distribution_by_resume"],
            "audit_overrides": frozen["audit_overrides"],
            "labeling_method": frozen["method"],
        },
        "bm25_only_baseline": {
            "overall": _avg_metrics(list(bm25_baseline_metrics.values())),
            "by_resume": bm25_baseline_metrics,
        },
        "reranker": {
            "model": "BAAI/bge-reranker-v2-m3",
            "cached_pairs": len(rerank_cache),
            **rerank_stats,
        },
        "models": report_models,
        "skipped_models": skipped_models,
    }
    RESULTS_PATH.write_text(json.dumps(final_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[COMPLETE] Results written to {RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
