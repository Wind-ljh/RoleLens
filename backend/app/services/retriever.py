"""Tech-Aware bm25s + pgvector (1024d BAAI/bge-m3) + RRF (k=60) hybrid retriever.

Features:
- TechAwareTokenizer loads canonical terms & aliases from `config/skill_taxonomy.json`
  and protects punctuation/case-sensitive technical terms (`C++`, `C#`, `.NET`,
  `Node.js`, `BGE-M3`, `LangGraph`, etc.) from being fragmented by `jieba`.
- BM25JobIndex supports disk persistence and versioned hot-reload (`reload_if_updated`).
- Dense vector retrieval works against PostgreSQL `pgvector` (`PgVectorDenseRetriever`)
  or an offline NumPy `InMemoryDenseRetriever` via injectable `EmbeddingProvider`.
- Reciprocal Rank Fusion (`reciprocal_rank_fusion`) merges rankings with `k=60`.
"""

from __future__ import annotations

import asyncio
import gc
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import bm25s
import jieba
import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.job import Job, JobEmbedding

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "config" / "skill_taxonomy.json"
DEFAULT_BM25_CACHE_DIR = REPO_ROOT / "data" / "indexes" / "bm25"
MAX_BM25_DOC_CHARS = 1500

DEFAULT_STOPWORDS: frozenset[str] = frozenset(
    {
        "的",
        "了",
        "和",
        "与",
        "及",
        "或",
        "在",
        "对",
        "为",
        "等",
        "中",
        "上",
        "下",
        "有",
        "是",
        "并",
        "能",
        "可",
        "以",
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "for",
        "with",
        "on",
    }
)

_PUNCT_ONLY_RE = re.compile(r"^[\W_]+$", re.UNICODE)


class TechAwareTokenizer:
    """Protects multi-symbol / mixed-case technical terms before running jieba."""

    def __init__(
        self,
        taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
        extra_protected_terms: Sequence[str] = (),
    ) -> None:
        self._canonical_map: dict[str, str] = {}
        self._protected_terms: list[str] = []
        self._load_terms(taxonomy_path, extra_protected_terms)
        self._pattern = self._compile_protected_pattern()

    def _load_terms(
        self,
        taxonomy_path: Path,
        extra_protected_terms: Sequence[str],
    ) -> None:
        raw_terms: dict[str, str] = {}
        if taxonomy_path.exists():
            data = json.loads(taxonomy_path.read_text(encoding="utf-8"))
            for item in data.get("skills", []):
                if not item.get("protect_in_tokenizer", True):
                    continue
                canonical = str(item["canonical"]).strip()
                if canonical:
                    raw_terms[canonical.lower()] = canonical
                for alias in item.get("aliases", []):
                    alias_str = str(alias).strip()
                    if alias_str:
                        # Keep alias display casing if it has special tech symbols (e.g. Node.js, BAAI/bge-m3),
                        # while mapping plain case variants cleanly to canonical form.
                        raw_terms.setdefault(alias_str.lower(), canonical)

        for term in extra_protected_terms:
            t = term.strip()
            if t:
                raw_terms.setdefault(t.lower(), t)

        # Sort longest-first so e.g. 'C++' matches before 'C', 'Node.js' before 'Node'
        self._canonical_map = raw_terms
        self._protected_terms = sorted(raw_terms.keys(), key=len, reverse=True)

    def _compile_protected_pattern(self) -> re.Pattern[str] | None:
        if not self._protected_terms:
            return None
        parts: list[str] = []
        for term in self._protected_terms:
            escaped = re.escape(term)
            # Only require non-alnum boundary on sides that start/end with ASCII alnum
            prefix = r"(?<![A-Za-z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
            suffix = r"(?![A-Za-z0-9_+.#])" if term[-1].isascii() and term[-1].isalnum() else ""
            parts.append(f"{prefix}{escaped}{suffix}")
        return re.compile("|".join(parts), re.IGNORECASE)

    def tokenize(self, text: str) -> list[str]:
        """Tokenize text while keeping protected technical terms completely intact."""
        if not text:
            return []

        tokens: list[str] = []

        def _tokenize_plain_segment(seg: str) -> None:
            if not seg or not seg.strip():
                return
            for tok in jieba.lcut(seg, cut_all=False):
                cleaned = tok.strip()
                if not cleaned or _PUNCT_ONLY_RE.match(cleaned):
                    continue
                low = cleaned.lower()
                if low in DEFAULT_STOPWORDS:
                    continue
                tokens.append(self._canonical_map.get(low, low))

        if self._pattern is None:
            _tokenize_plain_segment(text)
            return tokens

        pos = 0
        for match in self._pattern.finditer(text):
            start, end = match.span()
            if start > pos:
                _tokenize_plain_segment(text[pos:start])
            matched_lower = match.group(0).lower()
            canonical = self._canonical_map.get(matched_lower, match.group(0))
            tokens.append(canonical)
            pos = end

        if pos < len(text):
            _tokenize_plain_segment(text[pos:])

        return tokens


@dataclass(frozen=True, slots=True)
class RankedDoc:
    doc_id: str
    score: float
    rank: int


@dataclass(frozen=True, slots=True)
class HybridSearchHit:
    doc_id: str
    rrf_score: float
    bm25_rank: int | None
    dense_rank: int | None
    bm25_score: float | None
    dense_score: float | None


class BM25JobIndex:
    """bm25s sparse retriever with disk persistence and versioned hot-reload."""

    def __init__(
        self,
        tokenizer: TechAwareTokenizer | None = None,
    ) -> None:
        self.tokenizer = tokenizer or TechAwareTokenizer()
        self._retriever: bm25s.BM25 | None = None
        self._doc_ids: list[str] = []
        self.version: str = "0"
        self.corpus_version: str | None = None

    def build(
        self,
        docs: Sequence[tuple[str, str]],
        *,
        version: str = "1",
        corpus_version: str | None = None,
    ) -> None:
        self._doc_ids = [doc_id for doc_id, _ in docs]
        corpus_tokens = [
            self.tokenizer.tokenize(text[:MAX_BM25_DOC_CHARS]) for _, text in docs
        ]
        # Guard against completely empty tokenized docs
        safe_corpus = [toks if toks else ["__empty__"] for toks in corpus_tokens]
        retriever = bm25s.BM25()
        retriever.index(safe_corpus, show_progress=False)
        self._retriever = retriever
        self.version = version
        self.corpus_version = corpus_version

    def search(self, query: str, *, top_k: int = 10) -> list[RankedDoc]:
        if self._retriever is None or not self._doc_ids:
            return []
        query_tokens = self.tokenizer.tokenize(query)
        if not query_tokens:
            return []

        k = min(top_k, len(self._doc_ids))
        results, scores = self._retriever.retrieve(
            [query_tokens], k=k, show_progress=False
        )
        ranked: list[RankedDoc] = []
        for idx_pos in range(results.shape[1]):
            doc_idx = int(results[0, idx_pos])
            score = float(scores[0, idx_pos])
            if score <= 0.0:
                continue
            ranked.append(
                RankedDoc(
                    doc_id=self._doc_ids[doc_idx],
                    score=score,
                    rank=len(ranked) + 1,
                )
            )
        return ranked

    def save(self, index_dir: Path | str) -> None:
        if self._retriever is None:
            raise RuntimeError("Cannot save an unbuilt BM25JobIndex.")
        target = Path(index_dir)
        target.mkdir(parents=True, exist_ok=True)
        self._retriever.save(str(target))
        meta = {
            "version": self.version,
            "corpus_version": self.corpus_version,
            "doc_ids": self._doc_ids,
        }
        (target / "jobpilot_bm25_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def load(self, index_dir: Path | str) -> str:
        target = Path(index_dir)
        meta_path = target / "jobpilot_bm25_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self._retriever = bm25s.BM25.load(str(target), load_corpus=False)
        self._doc_ids = list(meta["doc_ids"])
        self.version = str(meta["version"])
        self.corpus_version = meta.get("corpus_version")
        return self.version

    def reload_if_updated(self, index_dir: Path | str) -> bool:
        """Reload index from disk only when persisted version differs from in-memory version."""
        meta_path = Path(index_dir) / "jobpilot_bm25_meta.json"
        if not meta_path.exists():
            return False
        disk_version = str(json.loads(meta_path.read_text(encoding="utf-8"))["version"])
        if disk_version == self.version and self._retriever is not None:
            return False
        self.load(index_dir)
        return True

    def clear_internal_buffers(self) -> None:
        """Sever internal bm25s matrix references to accelerate 2C2G memory reclamation."""
        self._retriever = None
        self._doc_ids = []


class BM25IndexManager:
    """2C2G memory-safe process-local bm25s index manager.

    Uses an `asyncio.Lock` to serialize index rebuilds, atomically swaps the active
    `BM25JobIndex` reference, explicitly deletes the previous instance, and triggers
    `gc.collect()` to prevent transient memory spikes.
    """

    def __init__(self, tokenizer: TechAwareTokenizer | None = None) -> None:
        self._tokenizer = tokenizer or TechAwareTokenizer()
        self._lock = asyncio.Lock()
        self._current_index: BM25JobIndex | None = None
        self._generation: int = 0
        self._corpus_version: str | None = None

    @property
    def current_index(self) -> BM25JobIndex | None:
        return self._current_index

    @property
    def version(self) -> str | None:
        return self._current_index.version if self._current_index is not None else None

    @property
    def corpus_version(self) -> str | None:
        return self._corpus_version

    def _swap_index(
        self,
        new_index: BM25JobIndex,
        *,
        corpus_version: str | None,
    ) -> str:
        old_index = self._current_index
        self._current_index = new_index
        self._corpus_version = corpus_version
        if old_index is not None:
            old_index.clear_internal_buffers()
            del old_index
            gc.collect()
        return new_index.version

    @staticmethod
    def _try_load_disk_cache(
        cache_dir: Path,
        expected_corpus_version: str,
        tokenizer: TechAwareTokenizer,
    ) -> BM25JobIndex | None:
        meta_path = cache_dir / "jobpilot_bm25_meta.json"
        if not meta_path.exists():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if str(meta.get("corpus_version") or "") != expected_corpus_version:
                return None
            idx = BM25JobIndex(tokenizer=tokenizer)
            idx.load(cache_dir)
            idx.corpus_version = expected_corpus_version
            return idx
        except Exception:  # noqa: BLE001
            return None

    async def refresh_from_docs(
        self,
        docs: Sequence[tuple[str, str]],
        *,
        corpus_version: str | None = None,
        cache_dir: Path | None = None,
    ) -> str:
        async with self._lock:
            self._generation += 1
            next_version = f"v{self._generation}"
            new_index = BM25JobIndex(tokenizer=self._tokenizer)
            await asyncio.to_thread(
                new_index.build,
                list(docs),
                version=next_version,
                corpus_version=corpus_version,
            )
            swapped_ver = self._swap_index(new_index, corpus_version=corpus_version)
            if cache_dir is not None and corpus_version is not None:
                try:
                    await asyncio.to_thread(new_index.save, cache_dir)
                except Exception:  # noqa: BLE001
                    pass
            return swapped_ver

    async def refresh_from_session(
        self,
        db_session: AsyncSession,
        *,
        corpus_version: str | None = None,
        cache_dir: Path | None = None,
    ) -> str:
        stmt = (
            select(Job.id, Job.title, Job.description_clean)
            .where(Job.is_active.is_(True))
            .order_by(Job.created_at.asc())
        )
        rows = (await db_session.execute(stmt)).all()
        docs = [
            (str(job_id), f"{title}\n{desc_clean}".strip()[:MAX_BM25_DOC_CHARS])
            for job_id, title, desc_clean in rows
        ]
        return await self.refresh_from_docs(
            docs, corpus_version=corpus_version, cache_dir=cache_dir
        )

    async def ensure_fresh(
        self,
        db_session: AsyncSession,
        *,
        corpus_version: str,
        cache_dir: Path | None = None,
    ) -> str:
        """Guarantee global active-corpus BM25 index matches `corpus_version`.

        Always loads from disk cache if matching, otherwise builds from ALL active jobs
        (never from a filtered subset) off the event loop via `asyncio.to_thread`.
        """
        if self._current_index is not None and self._corpus_version == corpus_version:
            return self._current_index.version

        async with self._lock:
            if self._current_index is not None and self._corpus_version == corpus_version:
                return self._current_index.version

            if cache_dir is not None:
                loaded = await asyncio.to_thread(
                    self._try_load_disk_cache,
                    cache_dir,
                    corpus_version,
                    self._tokenizer,
                )
                if loaded is not None:
                    self._generation += 1
                    return self._swap_index(loaded, corpus_version=corpus_version)

            stmt = (
                select(Job.id, Job.title, Job.description_clean)
                .where(Job.is_active.is_(True))
                .order_by(Job.created_at.asc())
            )
            rows = (await db_session.execute(stmt)).all()
            docs = [
                (str(job_id), f"{title}\n{desc_clean}".strip()[:MAX_BM25_DOC_CHARS])
                for job_id, title, desc_clean in rows
            ]
            self._generation += 1
            next_version = f"v{self._generation}"
            new_index = BM25JobIndex(tokenizer=self._tokenizer)
            await asyncio.to_thread(
                new_index.build,
                docs,
                version=next_version,
                corpus_version=corpus_version,
            )
            swapped_ver = self._swap_index(new_index, corpus_version=corpus_version)
            if cache_dir is not None:
                try:
                    await asyncio.to_thread(new_index.save, cache_dir)
                except Exception:  # noqa: BLE001
                    pass
            return swapped_ver


_default_bm25_manager: BM25IndexManager | None = None


def get_bm25_manager() -> BM25IndexManager:
    global _default_bm25_manager
    if _default_bm25_manager is None:
        _default_bm25_manager = BM25IndexManager()
    return _default_bm25_manager


class EmbeddingProvider(Protocol):
    """Injectable 1024-d BAAI/bge-m3 embedding client protocol."""

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]: ...


async def embed_single_text(
    provider: EmbeddingProvider, text: str, *, as_query: bool = False
) -> list[float]:
    if as_query and hasattr(provider, "embed_query"):
        return await asyncio.to_thread(provider.embed_query, text)
    return (await asyncio.to_thread(provider.embed_texts, [text]))[0]


class DenseRetriever(Protocol):
    """Dense 1024-d cosine similarity retriever interface."""

    async def search(self, query_vector: Sequence[float], *, top_k: int = 10) -> list[RankedDoc]: ...


class InMemoryDenseRetriever:
    """Offline NumPy 1024-d cosine retriever for deterministic unit testing."""

    def __init__(self, expected_dim: int = 1024) -> None:
        self.expected_dim = expected_dim
        self._doc_ids: list[str] = []
        self._matrix: np.ndarray | None = None

    def add_embeddings(self, items: Sequence[tuple[str, Sequence[float]]]) -> None:
        if not items:
            return
        vecs = np.asarray([vec for _, vec in items], dtype=np.float32)
        if vecs.ndim != 2 or vecs.shape[1] != self.expected_dim:
            raise ValueError(
                f"Expected embedding shape (N, {self.expected_dim}), got {vecs.shape}"
            )
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        normalized = vecs / norms

        self._doc_ids.extend(doc_id for doc_id, _ in items)
        if self._matrix is None:
            self._matrix = normalized
        else:
            self._matrix = np.vstack([self._matrix, normalized])

    async def search(
        self, query_vector: Sequence[float], *, top_k: int = 10
    ) -> list[RankedDoc]:
        if self._matrix is None or not self._doc_ids:
            return []
        q = np.asarray(query_vector, dtype=np.float32)
        if q.shape != (self.expected_dim,):
            raise ValueError(f"Expected query vector dim {self.expected_dim}, got {q.shape}")
        q_norm = float(np.linalg.norm(q))
        if q_norm == 0.0:
            return []
        sims = self._matrix @ (q / q_norm)
        order = np.argsort(-sims)[: min(top_k, len(self._doc_ids))]
        return [
            RankedDoc(
                doc_id=self._doc_ids[int(i)],
                score=float(sims[int(i)]),
                rank=pos + 1,
            )
            for pos, i in enumerate(order)
        ]


class PgVectorDenseRetriever:
    """PostgreSQL pgvector 1024-d cosine distance retriever on job_embeddings."""

    def __init__(self, db_session: AsyncSession, model_name: str = "BAAI/bge-m3") -> None:
        self.db_session = db_session
        self.model_name = model_name

    async def search(
        self, query_vector: Sequence[float], *, top_k: int = 10
    ) -> list[RankedDoc]:
        distance_expr = JobEmbedding.embedding.cosine_distance(list(query_vector))
        stmt = (
            select(JobEmbedding.job_id, distance_expr.label("distance"))
            .where(JobEmbedding.model_name == self.model_name)
            .order_by(distance_expr.asc())
            .limit(top_k)
        )
        rows = (await self.db_session.execute(stmt)).all()
        ranked: list[RankedDoc] = []
        seen_jobs: set[str] = set()
        for job_id, dist in rows:
            jid = str(job_id)
            if jid in seen_jobs:
                continue
            seen_jobs.add(jid)
            similarity = 1.0 - float(dist)
            ranked.append(
                RankedDoc(doc_id=jid, score=similarity, rank=len(ranked) + 1)
            )
        return ranked


def reciprocal_rank_fusion(
    bm25_results: Sequence[RankedDoc],
    dense_results: Sequence[RankedDoc],
    *,
    k: int = 60,
    top_k: int = 10,
) -> list[HybridSearchHit]:
    """Fuse sparse (bm25s) and dense (pgvector) rankings via Reciprocal Rank Fusion (k=60)."""
    bm25_map = {r.doc_id: r for r in bm25_results}
    dense_map = {r.doc_id: r for r in dense_results}

    all_doc_ids = sorted(set(bm25_map.keys()) | set(dense_map.keys()))
    hits: list[HybridSearchHit] = []
    for doc_id in all_doc_ids:
        b = bm25_map.get(doc_id)
        d = dense_map.get(doc_id)
        rrf = 0.0
        if b is not None:
            rrf += 1.0 / (k + b.rank)
        if d is not None:
            rrf += 1.0 / (k + d.rank)
        hits.append(
            HybridSearchHit(
                doc_id=doc_id,
                rrf_score=round(rrf, 8),
                bm25_rank=b.rank if b else None,
                dense_rank=d.rank if d else None,
                bm25_score=b.score if b else None,
                dense_score=d.score if d else None,
            )
        )

    hits.sort(key=lambda h: (-h.rrf_score, h.doc_id))
    return hits[:top_k]


class HybridRetriever:
    """Minimal Tech-Aware bm25s + 1024-d Dense + RRF (k=60) hybrid retrieval pipeline."""

    def __init__(
        self,
        *,
        bm25_index: BM25JobIndex,
        dense_retriever: DenseRetriever,
        embedding_provider: EmbeddingProvider,
        rrf_k: int = 60,
    ) -> None:
        self.bm25_index = bm25_index
        self.dense_retriever = dense_retriever
        self.embedding_provider = embedding_provider
        self.rrf_k = rrf_k

    async def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        candidate_k: int = 30,
    ) -> list[HybridSearchHit]:
        bm25_hits = self.bm25_index.search(query, top_k=candidate_k)
        query_vec = await embed_single_text(self.embedding_provider, query)
        dense_hits = await self.dense_retriever.search(query_vec, top_k=candidate_k)
        return reciprocal_rank_fusion(
            bm25_hits,
            dense_hits,
            k=self.rrf_k,
            top_k=top_k,
        )
