"""Cross-Encoder Reranker client with compact JD truncation and strict RRF fallback."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from backend.app.core.http_client import get_http_client

DEFAULT_RERANKER_MAX_CHARS = 480

_CORE_SECTION_RE = re.compile(
    r"(岗位职责|工作职责|职责描述|主要职责|任职要求|岗位要求|任职资格|应聘条件|招聘条件|专业要求|技能要求|加分项|优先条件)"
)


def build_compact_reranker_doc(
    job: Any,
    *,
    max_chars: int = DEFAULT_RERANKER_MAX_CHARS,
) -> str:
    """Build a compact Reranker input string (~300-400 tokens) to control cost & latency.

    Format:
      岗位：{title} | 城市：{city} | 学历：{degree} | 公司：{company}
      {extracted key responsibility/requirement excerpts or leading snippet}
    """
    title = str(getattr(job, "title", "") or "").strip()
    city = str(getattr(job, "city", "") or "").strip()
    degree = str(getattr(job, "degree_requirement", "") or "").strip()
    company = str(getattr(job, "company_name", "") or "").strip()
    desc_clean = str(getattr(job, "description_clean", "") or "").strip()

    header_parts = [f"岗位：{title}"]
    if city:
        header_parts.append(f"城市：{city}")
    if degree:
        header_parts.append(f"学历：{degree}")
    if company:
        header_parts.append(f"公司：{company}")
    header = " | ".join(header_parts)

    if len(header) >= max_chars:
        return header[:max_chars]

    remaining = max_chars - len(header) - 1
    if remaining <= 0 or not desc_clean:
        return header[:max_chars]

    # Prefer structured core chunks (responsibilities / requirements / majors / skills).
    # When a heading is stored as its own short chunk (e.g. "岗位职责："), include
    # following content chunks until we hit the char budget.
    raw_chunks = getattr(job, "description_chunks", None) or []
    priority_texts: list[str] = []
    if isinstance(raw_chunks, list) and raw_chunks:
        cleaned_chunks = [
            " ".join(str(ch.get("text") if isinstance(ch, dict) else "").split())
            for ch in raw_chunks
        ]
        cleaned_chunks = [t for t in cleaned_chunks if t]
        used_idx: set[int] = set()
        acc_len = 0
        for idx, compact in enumerate(cleaned_chunks):
            if _CORE_SECTION_RE.search(compact):
                if idx not in used_idx:
                    priority_texts.append(compact)
                    used_idx.add(idx)
                    acc_len += len(compact) + 1
                # Pull subsequent chunks if this matched chunk looks like a short heading
                if len(compact) <= 24:
                    for nxt in range(idx + 1, min(len(cleaned_chunks), idx + 6)):
                        if nxt in used_idx:
                            continue
                        nxt_txt = cleaned_chunks[nxt]
                        priority_texts.append(nxt_txt)
                        used_idx.add(nxt)
                        acc_len += len(nxt_txt) + 1
                        if acc_len >= remaining:
                            break
                if acc_len >= remaining:
                    break

    if priority_texts:
        body = "；".join(priority_texts)
    else:
        body = " ".join(desc_clean.split())

    if len(body) > remaining:
        body = body[: max(0, remaining - 1)].rstrip("，,；;、 ") + "…"
    return f"{header}\n{body}"[:max_chars]


@dataclass(frozen=True, slots=True)
class RerankScore:
    index: int
    relevance_score: float


@dataclass(frozen=True, slots=True)
class SafeRerankOutcome:
    scores: list[RerankScore] | None
    reranker_used: bool
    reranker_fallback: bool
    fallback_notice: str | None = None


class RerankerProvider(Protocol):
    """Injectable external Cross-Encoder Reranker interface."""

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> list[RerankScore]: ...


class SiliconFlowRerankerProvider:
    """Calls external SiliconFlow / OpenAI-compatible `/rerank` endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.siliconflow.cn/v1",
        model: str = "Qwen/Qwen3-Reranker-8B",
        timeout_seconds: float = 10.0,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> list[RerankScore]:
        if not documents:
            return []
        url = f"{self.base_url}/rerank"
        payload = {
            "model": self.model,
            "query": query,
            "documents": list(documents),
            "top_n": top_n or len(documents),
            "return_documents": False,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        resp = await get_http_client().post(
            url, json=payload, headers=headers, timeout=self.timeout_seconds
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ValueError("Invalid reranker results")

        scores: list[RerankScore] = []
        for item in data["results"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid reranker result item")
            index, score = item.get("index"), item.get("relevance_score")
            if isinstance(index, str) and index.strip().isdecimal():
                index = int(index)
            if type(index) is not int or type(score) not in (int, float, str):
                raise ValueError("Invalid reranker index or score")
            scores.append(RerankScore(index=index, relevance_score=float(score)))
        return scores


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class _ProviderIdentity:
    """Use instance identity even for unhashable or value-equal injected providers."""

    provider: RerankerProvider

    def __hash__(self) -> int:
        return id(self.provider)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _ProviderIdentity) and self.provider is other.provider


class SafeReranker:
    """Wraps a RerankerProvider and guarantees graceful fallback to RRF (never 500)."""

    def __init__(self, provider: RerankerProvider | None) -> None:
        self.provider = provider

    @property
    def cache_key(self) -> object:
        """The API constructs a new SiliconFlow provider for every request."""
        provider = self.provider
        if type(provider) is SiliconFlowRerankerProvider:
            return (provider.base_url, provider.model, provider.timeout_seconds, hash(provider.api_key))
        return _ProviderIdentity(provider) if provider is not None else None

    async def rerank_or_fallback(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> SafeRerankOutcome:
        if not documents:
            return SafeRerankOutcome(
                scores=[],
                reranker_used=False,
                reranker_fallback=False,
                fallback_notice=None,
            )

        if self.provider is None:
            return SafeRerankOutcome(
                scores=None,
                reranker_used=False,
                reranker_fallback=False,
                fallback_notice=None,
            )

        try:
            scores = await self.provider.rerank(query, documents, top_n=top_n)
            if not isinstance(scores, list):
                raise ValueError("Invalid reranker response")
            if not scores:
                return SafeRerankOutcome(
                    scores=None,
                    reranker_used=False,
                    reranker_fallback=True,
                    fallback_notice="精排服务返回空结果，已自动降级为 RRF 混合检索排序。",
                )
            # Validate injected providers too. Never partially apply a corrupt ranking.
            seen: set[int] = set()
            for score in scores:
                if (
                    not isinstance(score, RerankScore)
                    or type(score.index) is not int
                    or not 0 <= score.index < len(documents)
                    or score.index in seen
                    or type(score.relevance_score) not in (int, float)
                    or not math.isfinite(score.relevance_score)
                ):
                    raise ValueError("Invalid reranker score")
                seen.add(score.index)
            return SafeRerankOutcome(
                scores=scores,
                reranker_used=True,
                reranker_fallback=False,
                fallback_notice=None,
            )
        except Exception:  # External provider boundary; cancellation still propagates.
            return SafeRerankOutcome(
                scores=None,
                reranker_used=False,
                reranker_fallback=True,
                fallback_notice="精排服务暂不可用或返回异常，已自动降级为 RRF 混合检索排序。",
            )
