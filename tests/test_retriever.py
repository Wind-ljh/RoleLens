"""Tests for TechAwareTokenizer, persistent BM25JobIndex, and RRF (k=60) hybrid retrieval."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from threading import get_ident

import numpy as np
import pytest

from backend.app.services.retriever import (
    BM25JobIndex,
    HybridRetriever,
    InMemoryDenseRetriever,
    RankedDoc,
    TechAwareTokenizer,
    embed_single_text,
    reciprocal_rank_fusion,
)


def test_tech_aware_tokenizer_preserves_special_tech_terms() -> None:
    tokenizer = TechAwareTokenizer()
    text = "需要精通 C++、C#、.NET 与 Node.js，熟悉 BGE-M3 向量检索以及 LangGraph 智能体编排。"
    tokens = tokenizer.tokenize(text)

    for expected in ("C++", "C#", ".NET", "Node.js", "BGE-M3", "LangGraph"):
        assert expected in tokens, f"Expected intact token '{expected}' in {tokens}"

    # Verify lowercase / mixed-case variants also map cleanly without splitting
    lower_tokens = tokenizer.tokenize("熟悉 c++ 和 node.js，了解 bge-m3 与 langgraph")
    assert "C++" in lower_tokens
    assert "Node.js" in lower_tokens
    assert "BGE-M3" in lower_tokens
    assert "LangGraph" in lower_tokens


def test_bm25_index_persistence_and_versioned_reload(tmp_path: Path) -> None:
    docs_v1 = [
        ("job-1", "招聘 C++ 高性能后台工程师，熟悉 Linux 网络编程"),
        ("job-2", "招聘全栈工程师，精通 Node.js 与 React 前端开发"),
        ("job-3", "招聘大模型应用工程师，熟悉 BGE-M3 检索与 LangGraph 编排"),
    ]
    index_dir = tmp_path / "bm25_idx"

    idx = BM25JobIndex()
    idx.build(docs_v1, version="v1")
    idx.save(index_dir)

    reloaded = BM25JobIndex()
    loaded_ver = reloaded.load(index_dir)
    assert loaded_ver == "v1"

    hits = reloaded.search("BGE-M3 LangGraph", top_k=3)
    assert hits and hits[0].doc_id == "job-3"

    # Unchanged version on disk -> no reload
    assert reloaded.reload_if_updated(index_dir) is False

    # Bump version on disk -> triggers reload
    docs_v2 = docs_v1 + [("job-4", "招聘 .NET 与 C# 桌面客户端研发工程师")]
    idx.build(docs_v2, version="v2")
    idx.save(index_dir)

    assert reloaded.reload_if_updated(index_dir) is True
    assert reloaded.version == "v2"
    hits_v2 = reloaded.search("C# .NET", top_k=2)
    assert hits_v2 and hits_v2[0].doc_id == "job-4"


def test_rrf_k60_fusion_math_and_ranking() -> None:
    bm25_hits = [
        RankedDoc(doc_id="doc-A", score=8.5, rank=1),
        RankedDoc(doc_id="doc-B", score=7.0, rank=2),
        RankedDoc(doc_id="doc-C", score=5.0, rank=3),
    ]
    dense_hits = [
        RankedDoc(doc_id="doc-B", score=0.92, rank=1),
        RankedDoc(doc_id="doc-D", score=0.88, rank=2),
        RankedDoc(doc_id="doc-A", score=0.75, rank=3),
    ]

    fused = reciprocal_rank_fusion(bm25_hits, dense_hits, k=60, top_k=4)
    # doc-B: 1/62 + 1/61 = 0.03252247
    # doc-A: 1/61 + 1/63 = 0.03226646
    assert fused[0].doc_id == "doc-B"
    assert fused[1].doc_id == "doc-A"
    assert fused[0].rrf_score == pytest.approx(1 / 62 + 1 / 61, abs=1e-6)
    assert fused[1].rrf_score == pytest.approx(1 / 61 + 1 / 63, abs=1e-6)
    assert fused[0].bm25_rank == 2 and fused[0].dense_rank == 1


class _FakeEmbeddingProvider:
    """Deterministic 1024-d keyword-projection embedder for offline tests."""

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            vec = np.zeros(self.dim, dtype=np.float32)
            low = t.lower()
            if "bge-m3" in low or "langgraph" in low or "rag" in low or "检索" in low:
                vec[0] = 1.0
            if "c++" in low or "后端" in low:
                vec[1] = 1.0
            if "node.js" in low or "前端" in low:
                vec[2] = 1.0
            if float(np.linalg.norm(vec)) == 0.0:
                vec[10] = 1.0
            out.append(vec.tolist())
        return out


@pytest.mark.asyncio
async def test_embedding_runs_off_loop_and_preserves_query_mode() -> None:
    loop_thread = get_ident()

    class Provider:
        def embed_query(self, text: str) -> list[float]:
            assert get_ident() != loop_thread
            return [1.0]

        def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
            assert get_ident() != loop_thread
            return [[2.0]]

    provider = Provider()
    assert await embed_single_text(provider, "query", as_query=True) == [1.0]
    assert await embed_single_text(provider, "document") == [2.0]
    fallback = _FakeEmbeddingProvider()
    expected = fallback.embed_texts(["RAG"])[0]
    assert await embed_single_text(fallback, "RAG", as_query=True) == expected


@pytest.mark.asyncio
async def test_hybrid_retriever_combines_bm25_and_1024d_dense() -> None:
    docs = [
        ("job-cpp", "C++ 底层引擎开发，熟悉高性能并发服务"),
        ("job-ai", "AI 应用工程师，构建 BGE-M3 + LangGraph 检索智能体系统"),
        ("job-fe", "Web 前端工程师，熟练掌握 Node.js 与 TypeScript"),
    ]

    bm25 = BM25JobIndex()
    bm25.build(docs, version="v1")

    embedder = _FakeEmbeddingProvider(dim=1024)
    dense = InMemoryDenseRetriever(expected_dim=1024)
    vectors = embedder.embed_texts([text for _, text in docs])
    dense.add_embeddings([(doc_id, vec) for (doc_id, _), vec in zip(docs, vectors)])

    retriever = HybridRetriever(
        bm25_index=bm25,
        dense_retriever=dense,
        embedding_provider=embedder,
        rrf_k=60,
    )

    hits = await retriever.search("BGE-M3 LangGraph 检索系统", top_k=3)
    assert hits[0].doc_id == "job-ai"
    assert hits[0].bm25_rank == 1
    assert hits[0].dense_rank == 1
