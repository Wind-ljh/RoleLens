"""Signed internal batch ingestion endpoint: POST /internal/ingest/jobs.

Security & Memory Verification Order (Strict Mandate):
1. Enforce raw body byte limit (`<= 5MB` default) BEFORE full buffering -> `413`.
2. Read raw bytes `raw_body`, verify `HMAC-SHA256(secret, f"{ts}.{nonce}.".encode() + raw_body)`
   via `hmac.compare_digest` AND verify `X-Ingest-Timestamp` within `±300s` -> `401`.
3. ONLY AFTER signature & timestamp pass, check & record `X-Ingest-Nonce` in a bounded
   in-process `BoundedTTLCache(maxsize=10000, ttl=window)` -> `409` on replay.
4. Validate JSON schema & batch size `<= INGEST_MAX_BATCH_SIZE` (default `50`) -> `422`.
5. Execute single-transaction idempotent DB writes, then post-commit `bm25s` swap + GC.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections import OrderedDict
from collections.abc import Callable
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.schemas.ingest import IngestJobsBatchRequest, IngestJobsBatchResponse
from backend.app.services.ingest_service import IngestService
from backend.app.services.retriever import BM25IndexManager, get_bm25_manager

router = APIRouter(prefix="/internal/ingest", tags=["internal-ingest"])


class BoundedTTLCache:
    """Zero-dependency, thread-safe bounded TTL cache for Nonce replay protection.

    Avoids Redis and avoids database nonce tables to keep the 2C2G host lightweight.
    """

    def __init__(
        self,
        maxsize: int = 10000,
        ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if maxsize <= 0:
            raise ValueError("maxsize must be positive")
        self.maxsize = maxsize
        self.default_ttl = float(ttl_seconds)
        self._clock = clock
        self._store: OrderedDict[str, float] = OrderedDict()
        self._lock = Lock()

    def _evict_expired_unlocked(self, now: float) -> None:
        while self._store:
            oldest_key, expires_at = next(iter(self._store.items()))
            if expires_at <= now:
                self._store.pop(oldest_key, None)
            else:
                break

    def check_and_store(self, nonce: str, ttl_seconds: float | None = None) -> bool:
        """Return True and record `nonce` if unseen/expired; return False on active replay."""
        ttl = float(ttl_seconds if ttl_seconds is not None else self.default_ttl)
        now = self._clock()
        with self._lock:
            self._evict_expired_unlocked(now)
            existing_exp = self._store.get(nonce)
            if existing_exp is not None:
                if existing_exp > now:
                    return False
                self._store.pop(nonce, None)

            if len(self._store) >= self.maxsize:
                self._store.popitem(last=False)

            self._store[nonce] = now + ttl
            return True

    def __len__(self) -> int:
        with self._lock:
            self._evict_expired_unlocked(self._clock())
            return len(self._store)


_default_nonce_cache: BoundedTTLCache | None = None


def get_nonce_cache() -> BoundedTTLCache:
    global _default_nonce_cache
    if _default_nonce_cache is None:
        s = get_settings()
        _default_nonce_cache = BoundedTTLCache(
            maxsize=s.ingest_nonce_cache_maxsize,
            ttl_seconds=float(s.ingest_timestamp_window_seconds),
        )
    return _default_nonce_cache


def get_current_unix_ts() -> int:
    return int(time.time())


def compute_ingest_hmac_hex(
    secret: str,
    timestamp: str,
    nonce: str,
    raw_body: bytes,
) -> str:
    prefix = f"{timestamp}.{nonce}.".encode("utf-8")
    return hmac.new(
        secret.encode("utf-8"),
        prefix + raw_body,
        hashlib.sha256,
    ).hexdigest()


async def _read_bounded_raw_body(request: Request, max_bytes: int) -> bytes:
    """Enforce body size cap before buffering oversized payloads into 2C2G RAM."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Request body exceeds maximum allowed size ({max_bytes} bytes).",
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Request body exceeds maximum allowed size ({max_bytes} bytes).",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/jobs", response_model=IngestJobsBatchResponse)
async def ingest_jobs_batch(
    request: Request,
    settings: Settings = Depends(get_settings),
    nonce_cache: BoundedTTLCache = Depends(get_nonce_cache),
    now_ts: int = Depends(get_current_unix_ts),
    bm25_manager: BM25IndexManager = Depends(get_bm25_manager),
    db: AsyncSession = Depends(get_db_session),
) -> IngestJobsBatchResponse:
    # 1. Body size check (<= 5MB default -> 413)
    raw_body = await _read_bounded_raw_body(request, settings.ingest_max_body_bytes)

    # 2. Extract auth headers & check configured secret
    secret = settings.ingest_hmac_secret
    if not secret:
        raise HTTPException(
            status_code=401,
            detail="INGEST_HMAC_SECRET is not configured on host.",
        )

    ts_header = (request.headers.get("x-ingest-timestamp") or "").strip()
    nonce_header = (request.headers.get("x-ingest-nonce") or "").strip()
    sig_header = (request.headers.get("x-ingest-signature") or "").strip()

    if not ts_header or not nonce_header or not sig_header:
        raise HTTPException(
            status_code=401,
            detail="Missing required X-Ingest-Timestamp, X-Ingest-Nonce, or X-Ingest-Signature header.",
        )

    try:
        req_ts = int(ts_header)
    except ValueError as exc:
        raise HTTPException(
            status_code=401,
            detail="Malformed X-Ingest-Timestamp header.",
        ) from exc

    # Compute HMAC-SHA256 over f"{timestamp}.{nonce}.".encode() + raw_body
    expected_sig = compute_ingest_hmac_hex(secret, ts_header, nonce_header, raw_body)
    sig_valid = hmac.compare_digest(
        expected_sig.encode("ascii"),
        sig_header.lower().encode("utf-8"),
    )
    window = settings.ingest_timestamp_window_seconds
    ts_valid = abs(now_ts - req_ts) <= window

    if not sig_valid or not ts_valid:
        raise HTTPException(
            status_code=401,
            detail="Invalid HMAC signature or timestamp outside allowed window.",
        )

    # 3. Bounded TTLCache anti-replay check (ONLY reached after valid signature + timestamp)
    if not nonce_cache.check_and_store(nonce_header, ttl_seconds=float(window)):
        raise HTTPException(
            status_code=409,
            detail="Replay detected: X-Ingest-Nonce already consumed within window.",
        )

    # 4. Parse & validate Pydantic contract + max batch size (<= 50 default -> 422)
    try:
        batch = IngestJobsBatchRequest.model_validate_json(raw_body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=json.loads(exc.json(include_url=False)),
        ) from exc

    if len(batch.jobs) > settings.ingest_max_batch_size:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Batch contains {len(batch.jobs)} jobs, exceeding "
                f"INGEST_MAX_BATCH_SIZE={settings.ingest_max_batch_size}."
            ),
        )

    # 5. Transactional idempotent persistence + post-commit memory-safe bm25s refresh
    service = IngestService(db_session=db, bm25_manager=bm25_manager)
    return await service.ingest_batch(batch)
