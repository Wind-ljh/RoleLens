"""Offline MockTransport tests for UnifiedEmbeddingClient."""

from __future__ import annotations

import json

import httpx
import pytest

from backend.app.services.embedding_client import (
    DEFAULT_QWEN3_JOB_INSTRUCTION,
    DimensionMismatchError,
    UnifiedEmbeddingClient,
    build_model_spec,
)


def _vec(dim: int, val: float = 0.01) -> list[float]:
    return [val] * dim


def test_qwen3_query_prefix_and_dimensions_parameter() -> None:
    seen_payloads: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        n = len(body["input"])
        return httpx.Response(
            200,
            json={
                "data": [{"index": i, "embedding": _vec(1024)} for i in range(n)],
                "usage": {"prompt_tokens": 12 * n, "total_tokens": 12 * n},
            },
        )

    spec = build_model_spec("Qwen/Qwen3-Embedding-8B")
    assert spec.send_dimensions is True
    assert spec.query_instruction == DEFAULT_QWEN3_JOB_INSTRUCTION

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        client = UnifiedEmbeddingClient.from_spec(
            spec,
            api_key="test-key",
            retry_base_seconds=0.0,
            http_client=http,
        )
        docs = client.embed_documents(["后端工程师岗位正文"])
        q = client.embed_query("计算机本科 Python LangGraph 简历")

    assert len(docs) == 1 and len(docs[0]) == 1024
    assert len(q) == 1024
    assert seen_payloads[0]["dimensions"] == 1024
    assert seen_payloads[0]["input"][0] == "后端工程师岗位正文"  # NO Instruct prefix on docs
    assert seen_payloads[1]["dimensions"] == 1024
    assert seen_payloads[1]["input"][0].startswith("Instruct: ")
    assert "\nQuery:计算机本科 Python LangGraph 简历" in seen_payloads[1]["input"][0]

    summary = client.metrics.summarize()
    assert summary["requests"] == 2
    assert summary["retries"] == 0
    assert summary["prompt_tokens"] == 24
    assert summary["usage_is_estimated"] is False


def test_dimension_mismatch_raises_without_silent_truncation() -> None:
    def _bad_dim_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": _vec(4096)}],
                "usage": {"prompt_tokens": 5, "total_tokens": 5},
            },
        )

    spec = build_model_spec("Qwen/Qwen3-Embedding-8B")
    with httpx.Client(transport=httpx.MockTransport(_bad_dim_handler)) as http:
        client = UnifiedEmbeddingClient.from_spec(
            spec, api_key="test-key", retry_base_seconds=0.0, http_client=http
        )
        with pytest.raises(DimensionMismatchError, match="dim=4096"):
            client.embed_query("test")
    assert client.metrics.failures == 1


def test_transient_429_and_503_retry_with_metrics() -> None:
    state = {"calls": 0}

    def _flaky_handler(request: httpx.Request) -> httpx.Response:
        del request
        state["calls"] += 1
        if state["calls"] == 1:
            return httpx.Response(429, text="rate limited")
        if state["calls"] == 2:
            return httpx.Response(503, text="service unavailable")
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": _vec(1024)}],
                "usage": {"prompt_tokens": 8, "total_tokens": 8},
            },
        )

    spec = build_model_spec("BAAI/bge-m3")
    assert spec.send_dimensions is False
    assert spec.query_instruction is None

    with httpx.Client(transport=httpx.MockTransport(_flaky_handler)) as http:
        client = UnifiedEmbeddingClient.from_spec(
            spec, api_key="test-key", max_retries=3, retry_base_seconds=0.0, http_client=http
        )
        vec = client.embed_query("python")

    assert len(vec) == 1024
    assert state["calls"] == 3
    assert client.metrics.retries == 2
    assert client.metrics.failures == 0
    assert client.metrics.total_tokens == 8
