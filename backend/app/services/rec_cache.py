"""Bounded caches for resume vectors and fully ranked recommendation pools."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

import numpy as np

T = TypeVar("T")


class BoundedTTLCache(Generic[T]):
    """Thread-safe bounded LRU + TTL cache with optional entry & item/total weight caps."""

    def __init__(
        self,
        *,
        maxsize: int = 512,
        ttl_seconds: float = 1800.0,
        weight: Callable[[T], int] = lambda _: 1,
        max_entries: int | None = None,
        max_item_weight: int | None = None,
    ) -> None:
        self.maxsize = max(1, maxsize)
        self.ttl_seconds = max(1.0, ttl_seconds)
        self._weight = weight
        self.max_entries = max(1, max_entries) if max_entries is not None else None
        self.max_item_weight = (
            min(self.maxsize, max(1, max_item_weight))
            if max_item_weight is not None
            else self.maxsize
        )
        self._size = 0
        self._store: OrderedDict[Any, tuple[float, T, int]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @property
    def total_weight(self) -> int:
        with self._lock:
            return self._size

    def get(self, key: Any) -> T | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            expires_at, val, weight = entry
            if expires_at <= now:
                del self._store[key]
                self._size -= weight
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return val

    def set(self, key: Any, value: T) -> None:
        item_weight = max(0, int(self._weight(value)))
        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            if item_weight > self.max_item_weight:
                old = self._store.pop(key, None)
                if old is not None:
                    self._size -= old[2]
                return
            old = self._store.pop(key, None)
            if old is not None:
                self._size -= old[2]
            self._store[key] = (expires_at, value, item_weight)
            self._size += item_weight
            while self._store and (
                self._size > self.maxsize
                or (self.max_entries is not None and len(self._store) > self.max_entries)
            ):
                _, (_, _, evicted_weight) = self._store.popitem(last=False)
                self._size -= evicted_weight

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._size = 0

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


@dataclass(slots=True)
class _InFlightSlot:
    event: asyncio.Event = field(default_factory=asyncio.Event)
    result: Any = None
    error: BaseException | None = None
    done: bool = False


class AsyncSingleFlight:
    """Coalesce concurrent async calls sharing the same key with guaranteed `try/finally` cleanup."""

    def __init__(self) -> None:
        self._slots: dict[Any, _InFlightSlot] = {}

    @property
    def in_flight_count(self) -> int:
        return len(self._slots)

    async def run(
        self,
        key: Any,
        factory: Callable[[], Awaitable[T]],
    ) -> tuple[T, bool]:
        """Run `factory()` once per concurrent key; return `(value, was_coalesced)`."""
        existing = self._slots.get(key)
        if existing is not None:
            await existing.event.wait()
            if existing.error is not None:
                raise existing.error
            if existing.done:
                return existing.result, True
            # Leader vanished unexpectedly; fall through and compute cleanly.

        slot = _InFlightSlot()
        self._slots[key] = slot
        try:
            value = await factory()
            slot.result = value
            slot.done = True
            return value, False
        except BaseException as exc:
            slot.error = exc
            raise
        finally:
            if self._slots.get(key) is slot:
                self._slots.pop(key, None)
            slot.event.set()

    def clear(self) -> None:
        self._slots.clear()


# 2C2G memory budget for cached recommendation pools (~40 MB worst-case ceiling):
# simultaneously bounds distinct cached queries, single-query pool size, and total cached jobs.
REC_CACHE_MAX_ENTRIES = 128
REC_CACHE_MAX_JOBS_PER_ENTRY = 3_000
REC_CACHE_MAX_TOTAL_JOBS = 20_000


def recommendation_pool_weight(pool: CachedRecommendationPool) -> int:
    return max(1, len(pool.primary_items) + len(pool.gated_out_items))


_query_vector_cache: BoundedTTLCache[np.ndarray] = BoundedTTLCache(
    maxsize=512, ttl_seconds=3600.0
)
_rec_result_cache: BoundedTTLCache[CachedRecommendationPool] = BoundedTTLCache(
    maxsize=REC_CACHE_MAX_TOTAL_JOBS,
    ttl_seconds=1800.0,
    weight=recommendation_pool_weight,
    max_entries=REC_CACHE_MAX_ENTRIES,
    max_item_weight=REC_CACHE_MAX_JOBS_PER_ENTRY,
)
_job_inferred_skills_cache: BoundedTTLCache[tuple[str, ...]] = BoundedTTLCache(
    maxsize=5000, ttl_seconds=3600.0
)
_job_domains_cache: BoundedTTLCache[dict[str, float]] = BoundedTTLCache(
    maxsize=5000, ttl_seconds=3600.0
)
_rec_single_flight = AsyncSingleFlight()


def get_query_vector_cache() -> BoundedTTLCache[np.ndarray]:
    return _query_vector_cache


def get_rec_result_cache() -> BoundedTTLCache[CachedRecommendationPool]:
    return _rec_result_cache


def get_job_inferred_skills_cache() -> BoundedTTLCache[tuple[str, ...]]:
    return _job_inferred_skills_cache


def get_job_domains_cache() -> BoundedTTLCache[dict[str, float]]:
    return _job_domains_cache


def get_rec_single_flight() -> AsyncSingleFlight:
    return _rec_single_flight


def clear_all_recommendation_caches() -> None:
    _query_vector_cache.clear()
    _rec_result_cache.clear()
    _job_inferred_skills_cache.clear()
    _job_domains_cache.clear()
    _rec_single_flight.clear()
