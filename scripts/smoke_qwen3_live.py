"""Live end-to-end smoke test against real PostgreSQL + real SiliconFlow Qwen3-8B APIs.

Measures:
1. Cold authenticated request (real embed_query + real Qwen/Qwen3-Reranker-8B)
2. Warm identical request (cache hit, 0 extra Embedding/Reranker calls)
3. Pagination slice (offset=10, top_k=10, cache hit, distinct items, 0 extra calls)
4. Unauthenticated guest GET /api/jobs + POST /api/recommendations (0 Embedding/Reranker calls)
5. Actual truncated compact doc length vs raw JD length fed to Qwen/Qwen3-Reranker-8B
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.app.api.recommendations import get_reranker_provider
from backend.app.api.resumes import get_resume_embedding_provider
from backend.app.core.config import get_settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.main import app
from backend.app.models.job import Job
from backend.app.models.resume import Resume
from backend.app.models.user import UserProfile
from backend.app.services.embedding_client import UnifiedEmbeddingClient, build_model_spec
from backend.app.services.rec_cache import clear_all_recommendation_caches
from backend.app.services.reranker import (
    DEFAULT_RERANKER_MAX_CHARS,
    RerankScore,
    SiliconFlowRerankerProvider,
)


class _SpyEmbedder:
    def __init__(self, inner: UnifiedEmbeddingClient) -> None:
        self._inner = inner
        self.model = inner.model
        self.query_calls = 0
        self.last_query_len = 0

    def embed_query(self, query: str) -> list[float]:
        self.query_calls += 1
        self.last_query_len = len(query)
        return self._inner.embed_query(query)

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return self._inner.embed_texts(texts)


class _SpyReranker:
    def __init__(self, inner: SiliconFlowRerankerProvider) -> None:
        self._inner = inner
        self.model = inner.model
        self.calls = 0
        self.last_docs: list[str] = []
        self.last_elapsed_ms = 0

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> list[RerankScore]:
        self.calls += 1
        self.last_docs = list(documents)
        t0 = time.perf_counter()
        res = await self._inner.rerank(query, documents, top_n=top_n)
        self.last_elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return res


async def main() -> None:
    settings = get_settings()
    clear_all_recommendation_caches()

    spec = build_model_spec(settings.embedding_model)
    real_emb = UnifiedEmbeddingClient.from_spec(
        spec,
        api_key=settings.embedding_api_key or "",
        base_url=settings.embedding_base_url,
        timeout_seconds=30.0,
    )
    real_rr = SiliconFlowRerankerProvider(
        api_key=settings.reranker_api_key or "",
        base_url=settings.reranker_base_url,
        model=settings.reranker_model,
        timeout_seconds=float(settings.reranker_timeout_seconds),
    )
    spy_emb = _SpyEmbedder(real_emb)
    spy_rr = _SpyReranker(real_rr)

    async with AsyncSessionLocal() as db:
        resume = (
            await db.execute(
                select(Resume)
                .where(Resume.is_active.is_(True))
                .order_by(Resume.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if resume is None:
            resume = (
                await db.execute(select(Resume).order_by(Resume.created_at.desc()).limit(1))
            ).scalar_one()
        user = await db.get(UserProfile, resume.user_id)
        assert user is not None

        raw_lens = [
            len(str(row[0] or ""))
            for row in (
                await db.execute(
                    select(Job.description_clean).where(Job.is_active.is_(True))
                )
            ).all()
        ]
        user_id = str(user.id)
        resume_id = str(resume.id)

    app.dependency_overrides[get_resume_embedding_provider] = lambda: spy_emb
    app.dependency_overrides[get_reranker_provider] = lambda: spy_rr

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Unauthenticated guest check (MUST trigger 0 Reranker & 0 Embedding calls)
            g_jobs = await client.get("/api/jobs?page=1&page_size=10")
            g_rec = await client.post(
                "/api/recommendations",
                json={"resume_id": resume_id, "top_k": 10},
            )
            guest_report = {
                "jobs_status": g_jobs.status_code,
                "rec_status": g_rec.status_code,
                "guest_reranker_used": g_rec.json().get("reranker_used"),
                "guest_embed_calls": spy_emb.query_calls,
                "guest_rerank_calls": spy_rr.calls,
            }

            clear_all_recommendation_caches()
            headers = {"X-User-Id": user_id}

            # 2. Cold authenticated request
            t0 = time.perf_counter()
            r_cold = await client.post(
                "/api/recommendations",
                json={"resume_id": resume_id, "top_k": 10, "offset": 0},
                headers=headers,
            )
            cold_wall_ms = int((time.perf_counter() - t0) * 1000)
            b_cold = r_cold.json()
            cold_ids = [x["job_id"] for x in b_cold.get("primary_items", [])]

            doc_lens = [len(d) for d in spy_rr.last_docs]
            cold_report: dict[str, Any] = {
                "status": r_cold.status_code,
                "cache_hit": b_cold.get("cache_hit"),
                "reranker_used": b_cold.get("reranker_used"),
                "reranker_fallback": b_cold.get("reranker_fallback"),
                "fallback_notice": b_cold.get("fallback_notice"),
                "wall_ms": cold_wall_ms,
                "timing_ms": b_cold.get("timing_ms"),
                "reranker_http_ms": spy_rr.last_elapsed_ms,
                "embed_query_calls": spy_emb.query_calls,
                "rerank_calls": spy_rr.calls,
                "rerank_pool_docs": len(doc_lens),
                "compact_doc_avg_chars": round(sum(doc_lens) / len(doc_lens), 1) if doc_lens else 0,
                "compact_doc_max_chars": max(doc_lens) if doc_lens else 0,
                "compact_doc_limit": DEFAULT_RERANKER_MAX_CHARS,
                "corpus_raw_jd_avg_chars": round(sum(raw_lens) / len(raw_lens), 1) if raw_lens else 0,
                "corpus_raw_jd_max_chars": max(raw_lens) if raw_lens else 0,
                "page1_count": len(cold_ids),
                "top3_titles": [
                    f"{x['title']} ({x['match_score']}%)"
                    for x in b_cold.get("primary_items", [])[:3]
                ],
            }

            # 3. Warm identical request
            emb_before = spy_emb.query_calls
            rr_before = spy_rr.calls
            t1 = time.perf_counter()
            r_warm = await client.post(
                "/api/recommendations",
                json={"resume_id": resume_id, "top_k": 10, "offset": 0},
                headers=headers,
            )
            warm_wall_ms = int((time.perf_counter() - t1) * 1000)
            b_warm = r_warm.json()
            warm_report = {
                "status": r_warm.status_code,
                "cache_hit": b_warm.get("cache_hit"),
                "wall_ms": warm_wall_ms,
                "timing_ms": b_warm.get("timing_ms"),
                "extra_embed_calls": spy_emb.query_calls - emb_before,
                "extra_rerank_calls": spy_rr.calls - rr_before,
                "same_ids_as_cold": [x["job_id"] for x in b_warm.get("primary_items", [])] == cold_ids,
            }

            # 4. Pagination slice (offset=10, top_k=10)
            emb_before = spy_emb.query_calls
            rr_before = spy_rr.calls
            t2 = time.perf_counter()
            r_p2 = await client.post(
                "/api/recommendations",
                json={"resume_id": resume_id, "top_k": 10, "offset": 10},
                headers=headers,
            )
            p2_wall_ms = int((time.perf_counter() - t2) * 1000)
            b_p2 = r_p2.json()
            p2_ids = [x["job_id"] for x in b_p2.get("primary_items", [])]
            page2_report = {
                "status": r_p2.status_code,
                "cache_hit": b_p2.get("cache_hit"),
                "wall_ms": p2_wall_ms,
                "timing_ms": b_p2.get("timing_ms"),
                "extra_embed_calls": spy_emb.query_calls - emb_before,
                "extra_rerank_calls": spy_rr.calls - rr_before,
                "page2_count": len(p2_ids),
                "overlap_with_page1": len(set(cold_ids) & set(p2_ids)),
            }

            print(
                json.dumps(
                    {
                        "embedding_model": settings.embedding_model,
                        "reranker_model": settings.reranker_model,
                        "guest_guard": guest_report,
                        "cold_authenticated": cold_report,
                        "warm_cache_hit": warm_report,
                        "pagination_slice": page2_report,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
    finally:
        app.dependency_overrides.clear()


if __name__ == "__main__":
    asyncio.run(main())
