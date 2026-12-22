"""Lightweight bounded LRU/TTL caches for recommendation cost & latency defense.

Zero Redis dependency (fits 2C2G single-worker architecture):
1. `QueryVectorCache`: caches 1024-d resume query vectors keyed by `(resume_content_hash, model_name)`.
2. `RecommendationResultCache`: caches sorted Top-50 recommendation results keyed by
   `(user_id, resume_content_hash, profile_fingerprint, embedding_model, reranker_model, filters, corpus_version)`.
   Supports instant pagination slicing (`[offset : offset + top_k]`) with ZERO external API calls.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

import numpy as np

T = TypeVar("T")


class BoundedTTLCache(Generic[T]):
    """Thread-safe bounded LRU + TTL cache (no external dependencies)."""

    def __init__(self, *, maxsize: int = 512, ttl_seconds: float = 1800.0) -> None:
        self.maxsize = max(1, maxsize)
        self.ttl_seconds = max(1.0, ttl_seconds)
        self._store: OrderedDict[Any, tuple[float, T]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: Any) -> T | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            expires_at, val = entry
            if expires_at <= now:
                del self._store[key]
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return val

    def set(self, key: Any, value: T) -> None:
        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (expires_at, value)
            while len(self._store) > self.maxsize:
                self._store.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._store)


@dataclass(frozen=True, slots=True)
class CachedRecommendationPool:
    primary_items: list[Any]
    gated_out_items: list[Any]
    reranker_used: bool
    reranker_fallback: bool
    fallback_notice: str | None


def compute_resume_content_hash(file_hash: str | None, outbound_query_text: str) -> str:
    raw = f"{file_hash or ''}|{outbound_query_text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def compute_profile_fingerprint(user: Any) -> str:
    payload = {
        "edu": getattr(user, "education_level", None),
        "coh": getattr(user, "graduation_cohort", None),
        "cities": list(getattr(user, "target_cities", None) or []),
        "cats": list(getattr(user, "target_categories", None) or []),
        "types": list(getattr(user, "target_job_types", None) or []),
        "months": getattr(user, "available_months", None),
        "salary": getattr(user, "expected_salary_min", None),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


_query_vector_cache: BoundedTTLCache[np.ndarray] = BoundedTTLCache(
    maxsize=512, ttl_seconds=3600.0
)
_rec_result_cache: BoundedTTLCache[CachedRecommendationPool] = BoundedTTLCache(
    maxsize=512, ttl_seconds=1800.0
)


def get_query_vector_cache() -> BoundedTTLCache[np.ndarray]:
    return _query_vector_cache


def get_rec_result_cache() -> BoundedTTLCache[CachedRecommendationPool]:
    return _rec_result_cache


def clear_all_recommendation_caches() -> None:
    _query_vector_cache.clear()
    _rec_result_cache.clear()
