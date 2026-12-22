"""External Stateless Worker HMAC-signed batch ingestion client.

Responsibilities:
- Builds `X-Ingest-Timestamp`, `X-Ingest-Nonce`, and `X-Ingest-Signature`
  (`HMAC-SHA256(secret, f"{ts}.{nonce}.".encode() + raw_body)`).
- Automatically slices job lists into batches of `<= 50` items.
- Retries with exponential backoff ONLY on network/timeout errors or HTTP `5xx`
  responses; fails fast without retry on HTTP `4xx` client errors.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from backend.app.schemas.ingest import (
    IngestCheckpointUpdate,
    IngestJobRecord,
    IngestJobsBatchRequest,
    IngestJobsBatchResponse,
)


class IngestPushHTTPError(RuntimeError):
    """Raised when the main host rejects an ingest push batch."""

    def __init__(self, status_code: int, body_text: str) -> None:
        self.status_code = status_code
        self.body_text = body_text
        super().__init__(f"Ingest HTTP {status_code}: {body_text[:400]}")


@dataclass(frozen=True, slots=True)
class PreparedIngestBatch:
    batch_index: int
    total_batches: int
    job_count: int
    has_checkpoint: bool
    raw_body: bytes
    headers: dict[str, str]


def build_signed_ingest_headers(
    secret: str,
    raw_body: bytes,
    *,
    timestamp: int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    if not secret:
        raise ValueError("HMAC secret must not be empty.")
    ts_str = str(timestamp if timestamp is not None else int(time.time()))
    nonce_str = nonce or secrets.token_hex(16)
    mac_payload = f"{ts_str}.{nonce_str}.".encode("utf-8") + raw_body
    signature = hmac.new(
        secret.encode("utf-8"),
        mac_payload,
        hashlib.sha256,
    ).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Ingest-Timestamp": ts_str,
        "X-Ingest-Nonce": nonce_str,
        "X-Ingest-Signature": signature,
    }


def split_job_batches(
    jobs: Sequence[IngestJobRecord],
    max_batch_size: int = 50,
) -> list[list[IngestJobRecord]]:
    if not (1 <= max_batch_size <= 50):
        raise ValueError(f"max_batch_size must be between 1 and 50, got {max_batch_size}")
    if not jobs:
        return []
    return [
        list(jobs[idx : idx + max_batch_size])
        for idx in range(0, len(jobs), max_batch_size)
    ]


class IngestPushClient:
    """Stateless HTTP push client from External Worker to 2C2G Main Host."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        hmac_secret: str,
        batch_size: int = 50,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], int] = lambda: int(time.time()),
    ) -> None:
        if not (1 <= batch_size <= 50):
            raise ValueError("batch_size must be in [1, 50]")
        self.endpoint_url = endpoint_url
        self.hmac_secret = hmac_secret
        self.batch_size = batch_size
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.timeout_seconds = timeout_seconds
        self._external_client = http_client
        self._sleep_fn = sleep_fn
        self._clock_fn = clock_fn

    def prepare_batches(
        self,
        jobs: Sequence[IngestJobRecord],
        checkpoint: IngestCheckpointUpdate | None = None,
    ) -> list[PreparedIngestBatch]:
        slices = split_job_batches(jobs, max_batch_size=self.batch_size)
        if not slices and checkpoint is not None:
            slices = [[]]

        total = len(slices)
        prepared: list[PreparedIngestBatch] = []
        for idx, job_slice in enumerate(slices):
            is_last = idx == total - 1
            batch_cp = checkpoint if is_last else None
            req_obj = IngestJobsBatchRequest(jobs=job_slice, checkpoint=batch_cp)
            raw_body = req_obj.model_dump_json().encode("utf-8")
            headers = build_signed_ingest_headers(
                self.hmac_secret,
                raw_body,
                timestamp=self._clock_fn(),
            )
            prepared.append(
                PreparedIngestBatch(
                    batch_index=idx + 1,
                    total_batches=total,
                    job_count=len(job_slice),
                    has_checkpoint=(batch_cp is not None),
                    raw_body=raw_body,
                    headers=headers,
                )
            )
        return prepared

    def _send_single_batch_with_retry(
        self,
        client: httpx.Client,
        raw_body: bytes,
    ) -> IngestJobsBatchResponse:
        attempt = 0
        while True:
            # Generate fresh timestamp & nonce per attempt so retries never collide with replay cache
            headers = build_signed_ingest_headers(
                self.hmac_secret,
                raw_body,
                timestamp=self._clock_fn(),
            )
            try:
                resp = client.post(
                    self.endpoint_url,
                    content=raw_body,
                    headers=headers,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt >= self.max_retries:
                    raise
                delay = self.backoff_base_seconds * (2**attempt)
                self._sleep_fn(delay)
                attempt += 1
                continue

            if 200 <= resp.status_code < 300:
                return IngestJobsBatchResponse.model_validate_json(resp.content)

            # 4xx client errors: fail fast immediately (never blind-retry)
            if 400 <= resp.status_code < 500:
                raise IngestPushHTTPError(resp.status_code, resp.text)

            # 5xx server errors: retry with exponential backoff up to max_retries
            if attempt >= self.max_retries:
                raise IngestPushHTTPError(resp.status_code, resp.text)

            delay = self.backoff_base_seconds * (2**attempt)
            self._sleep_fn(delay)
            attempt += 1

    def push_jobs(
        self,
        jobs: Sequence[IngestJobRecord],
        checkpoint: IngestCheckpointUpdate | None = None,
    ) -> list[IngestJobsBatchResponse]:
        prepared_batches = self.prepare_batches(jobs, checkpoint=checkpoint)
        if not prepared_batches:
            return []

        responses: list[IngestJobsBatchResponse] = []
        if self._external_client is not None:
            for b in prepared_batches:
                responses.append(
                    self._send_single_batch_with_retry(self._external_client, b.raw_body)
                )
            return responses

        with httpx.Client(timeout=self.timeout_seconds) as client:
            for b in prepared_batches:
                responses.append(
                    self._send_single_batch_with_retry(client, b.raw_body)
                )
        return responses

    @staticmethod
    def summarize_responses(
        responses: Sequence[IngestJobsBatchResponse],
    ) -> dict[str, Any]:
        return {
            "batches_sent": len(responses),
            "inserted": sum(r.inserted for r in responses),
            "updated": sum(r.updated for r in responses),
            "unchanged": sum(r.unchanged for r in responses),
            "embeddings_upserted": sum(r.embeddings_upserted for r in responses),
            "checkpoint_updated": any(r.checkpoint_updated for r in responses),
            "bm25_refreshed": any(r.bm25_refreshed for r in responses),
            "final_bm25_version": responses[-1].bm25_index_version if responses else None,
        }
