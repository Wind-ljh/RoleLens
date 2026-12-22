"""Unified OpenAI-compatible 1024-d Embedding client for RoleLens & offline evaluation.

Design guarantees:
- Strict 1024-d dimension verification (`DimensionMismatchError`, NEVER silently truncates).
- Optional explicit `dimensions` request parameter (required by Qwen3-Embedding-8B).
- Official Qwen3 query instruction prefix (`Instruct: {task}\nQuery:{query}`) applied
  ONLY in `embed_query`; `embed_documents` always embeds raw passage text as-is.
- Exponential backoff retry on 429 / 5xx / network timeout errors.
- Accurate per-request latency, retry, failure, and token usage metrics.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import numpy as np

logger = logging.getLogger("jobpilot.embedding_client")

DEFAULT_QWEN3_JOB_INSTRUCTION = (
    "Given a candidate resume profile, retrieve matching campus recruitment and "
    "internship job postings across all academic majors and job functions."
)


class DimensionMismatchError(ValueError):
    """Raised when an embedding endpoint returns a vector with unexpected dimension."""


@dataclass(frozen=True, slots=True)
class EmbeddingModelSpec:
    model_name: str
    slug: str
    expected_dim: int = 1024
    send_dimensions: bool = False
    query_instruction: str | None = None
    price_per_m_tokens_rmb: float = 0.0
    pricing_note: str = ""


MODEL_SPECS: dict[str, EmbeddingModelSpec] = {
    "BAAI/bge-m3": EmbeddingModelSpec(
        model_name="BAAI/bge-m3",
        slug="bge_m3",
        expected_dim=1024,
        send_dimensions=False,
        query_instruction=None,
        price_per_m_tokens_rmb=0.0,
        pricing_note="SiliconFlow 标准版免费（Pro 版参考 ¥0.07/M tokens）",
    ),
    "Qwen/Qwen3-Embedding-0.6B": EmbeddingModelSpec(
        model_name="Qwen/Qwen3-Embedding-0.6B",
        slug="qwen3_emb_0_6b",
        expected_dim=1024,
        send_dimensions=False,
        query_instruction=DEFAULT_QWEN3_JOB_INSTRUCTION,
        price_per_m_tokens_rmb=0.0,
        pricing_note="SiliconFlow Serverless 免费",
    ),
    "Qwen/Qwen3-Embedding-8B": EmbeddingModelSpec(
        model_name="Qwen/Qwen3-Embedding-8B",
        slug="qwen3_emb_8b",
        expected_dim=1024,
        send_dimensions=True,
        query_instruction=DEFAULT_QWEN3_JOB_INSTRUCTION,
        price_per_m_tokens_rmb=0.10,
        pricing_note="SiliconFlow 参考 ¥0.10/M tokens（限免活动期可能为 ¥0）",
    ),
}


def build_model_spec(model_name: str) -> EmbeddingModelSpec:
    if model_name in MODEL_SPECS:
        return MODEL_SPECS[model_name]
    safe_slug = (
        model_name.lower()
        .replace("/", "_")
        .replace("-", "_")
        .replace(".", "_")
    )
    is_qwen3 = "qwen3-embedding" in model_name.lower()
    is_8b = "8b" in model_name.lower()
    return EmbeddingModelSpec(
        model_name=model_name,
        slug=safe_slug,
        expected_dim=1024,
        send_dimensions=is_qwen3 and is_8b,
        query_instruction=DEFAULT_QWEN3_JOB_INSTRUCTION if is_qwen3 else None,
        price_per_m_tokens_rmb=0.0,
        pricing_note="自定义模型（未内置单价）",
    )


def format_qwen3_query(instruction: str, query: str) -> str:
    """Apply the official Qwen3-Embedding query instruction format."""
    return f"Instruct: {instruction}\nQuery:{query}"


@dataclass(slots=True)
class EmbeddingCallMetrics:
    requests: int = 0
    retries: int = 0
    failures: int = 0
    prompt_tokens: int = 0
    total_tokens: int = 0
    usage_is_estimated: bool = False
    batch_latencies_ms: list[float] = field(default_factory=list)
    single_latencies_ms: list[float] = field(default_factory=list)

    def summarize(self) -> dict[str, Any]:
        def _pct(vals: list[float], p: float) -> float | None:
            if not vals:
                return None
            return round(float(np.percentile(np.asarray(vals, dtype=np.float64), p)), 1)

        return {
            "requests": self.requests,
            "retries": self.retries,
            "failures": self.failures,
            "prompt_tokens": self.prompt_tokens,
            "total_tokens": self.total_tokens,
            "usage_is_estimated": self.usage_is_estimated,
            "batch_count": len(self.batch_latencies_ms),
            "batch_total_ms": round(sum(self.batch_latencies_ms), 1),
            "batch_p50_ms": _pct(self.batch_latencies_ms, 50),
            "batch_p95_ms": _pct(self.batch_latencies_ms, 95),
            "single_count": len(self.single_latencies_ms),
            "single_p50_ms": _pct(self.single_latencies_ms, 50),
            "single_p95_ms": _pct(self.single_latencies_ms, 95),
        }


class UnifiedEmbeddingClient:
    """HTTP-based OpenAI-compatible embedding client with strict dim validation & metrics."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.siliconflow.cn/v1",
        model: str = "BAAI/bge-m3",
        expected_dim: int = 1024,
        send_dimensions: bool = False,
        query_instruction: str | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        retry_base_seconds: float = 1.0,
        batch_size: int = 16,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.expected_dim = expected_dim
        self.send_dimensions = send_dimensions
        self.query_instruction = query_instruction
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self.batch_size = max(1, batch_size)
        self._external_client = http_client
        self.metrics = EmbeddingCallMetrics()

    @classmethod
    def from_spec(
        cls,
        spec: EmbeddingModelSpec,
        *,
        api_key: str,
        base_url: str = "https://api.siliconflow.cn/v1",
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        retry_base_seconds: float = 1.0,
        batch_size: int = 16,
        http_client: httpx.Client | None = None,
    ) -> UnifiedEmbeddingClient:
        return cls(
            api_key=api_key,
            base_url=base_url,
            model=spec.model_name,
            expected_dim=spec.expected_dim,
            send_dimensions=spec.send_dimensions,
            query_instruction=spec.query_instruction,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            retry_base_seconds=retry_base_seconds,
            batch_size=batch_size,
            http_client=http_client,
        )

    def _estimate_tokens(self, texts: Sequence[str]) -> int:
        return sum(max(1, len(t) // 2) for t in texts)

    def _post_batch(self, texts: Sequence[str], *, is_single: bool) -> list[list[float]]:
        url = f"{self.base_url}/embeddings"
        payload: dict[str, Any] = {
            "model": self.model,
            "input": list(texts),
        }
        if self.send_dimensions:
            payload["dimensions"] = self.expected_dim

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        own_client = self._external_client is None
        client = self._external_client or httpx.Client(timeout=self.timeout_seconds)
        try:
            last_exc: Exception | None = None
            for attempt in range(self.max_retries + 1):
                if attempt > 0:
                    self.metrics.retries += 1
                    sleep_s = self.retry_base_seconds * (2 ** (attempt - 1))
                    if sleep_s > 0:
                        time.sleep(sleep_s)
                t0 = time.perf_counter()
                try:
                    self.metrics.requests += 1
                    resp = client.post(url, headers=headers, json=payload)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    if resp.status_code in (429, 500, 502, 503, 504):
                        last_exc = httpx.HTTPStatusError(
                            f"HTTP {resp.status_code}: {resp.text[:160]}",
                            request=resp.request,
                            response=resp,
                        )
                        if attempt < self.max_retries:
                            logger.warning(
                                "Embedding %s transient HTTP %d (attempt %d/%d)",
                                self.model,
                                resp.status_code,
                                attempt + 1,
                                self.max_retries + 1,
                            )
                            continue
                        self.metrics.failures += 1
                        raise last_exc

                    if resp.status_code != 200:
                        self.metrics.failures += 1
                        raise RuntimeError(
                            f"Embedding {self.model} HTTP {resp.status_code}: {resp.text[:240]}"
                        )

                    body = resp.json()
                    data_items = sorted(
                        list(body.get("data") or []),
                        key=lambda x: int(x.get("index", 0)),
                    )
                    if len(data_items) != len(texts):
                        self.metrics.failures += 1
                        raise RuntimeError(
                            f"Embedding {self.model} returned {len(data_items)} vectors for {len(texts)} inputs"
                        )

                    vectors: list[list[float]] = []
                    for item in data_items:
                        vec = [float(v) for v in (item.get("embedding") or [])]
                        if len(vec) != self.expected_dim:
                            self.metrics.failures += 1
                            raise DimensionMismatchError(
                                f"Model {self.model} returned dim={len(vec)}, expected {self.expected_dim} "
                                f"(silent truncation strictly forbidden)."
                            )
                        vectors.append(vec)

                    usage = body.get("usage")
                    if isinstance(usage, dict) and usage.get("total_tokens") is not None:
                        p_tok = int(usage.get("prompt_tokens", usage["total_tokens"]))
                        t_tok = int(usage["total_tokens"])
                        self.metrics.prompt_tokens += p_tok
                        self.metrics.total_tokens += t_tok
                    else:
                        est = self._estimate_tokens(texts)
                        self.metrics.prompt_tokens += est
                        self.metrics.total_tokens += est
                        self.metrics.usage_is_estimated = True

                    if is_single:
                        self.metrics.single_latencies_ms.append(elapsed_ms)
                    else:
                        self.metrics.batch_latencies_ms.append(elapsed_ms)
                    return vectors

                except DimensionMismatchError:
                    raise
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        continue
                    self.metrics.failures += 1
                    raise
            raise RuntimeError(f"Embedding {self.model} failed: {last_exc}")
        finally:
            if own_client:
                client.close()

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed document/job texts strictly without query instruction prefixes."""
        if not texts:
            return []
        all_vecs: list[list[float]] = []
        for idx in range(0, len(texts), self.batch_size):
            chunk = texts[idx : idx + self.batch_size]
            all_vecs.extend(self._post_batch(chunk, is_single=False))
        return all_vecs

    def embed_query(self, query: str) -> list[float]:
        """Embed a single query, applying Qwen3 `Instruct:` prefix when configured."""
        formatted = (
            format_qwen3_query(self.query_instruction, query)
            if self.query_instruction
            else query
        )
        return self._post_batch([formatted], is_single=True)[0]

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Compatibility shim implementing `EmbeddingProvider` protocol."""
        return self.embed_documents(texts)
