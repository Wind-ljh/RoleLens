"""Comprehensive offline unit tests for Phase 4A internal signed batch ingestion.

Covers:
1. Valid HMAC signature initial insert + UTC timestamp normalization + skill linking.
2. Idempotent second push (same content_hash) skipping version bump while refreshing
   `last_verified_active_at` and avoiding redundant `bm25s` rebuilds.
3. Same `content_hash` upserting a new embedding model (`Pro/BAAI/bge-m3`).
4. Changed `content_hash` creating `v2` in `job_versions` and refreshing skills/embeddings/BM25.
5. Invalid signature -> `401` (without polluting `BoundedTTLCache`).
6. Out-of-window timestamp (`±300s`) -> `401` (without polluting `BoundedTTLCache`).
7. Duplicate Nonce replay -> `409`.
8. Batch size > 50 -> `422`.
9. Raw body size > limit -> `413`.
10. `bm25s` atomic reference swap + explicit old index garbage collection (`weakref` proof).
11. `IngestPushClient` batch splitting (`<=50`), `5xx`/timeout exponential backoff retry,
    `4xx` fast-fail, and `worker/run_batch.py --dry-run` CLI verification.
"""

from __future__ import annotations

import json
import weakref
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.internal_ingest import (
    BoundedTTLCache,
    get_current_unix_ts,
    get_nonce_cache,
)
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.job import (
    Job,
    JobEmbedding,
    JobSource,
    JobVersion,
    SourceCheckpoint,
)
from backend.app.models.skill import JobSkill, Skill
from backend.app.schemas.ingest import (
    IngestCheckpointUpdate,
    IngestChunkItem,
    IngestEmbeddingItem,
    IngestJobRecord,
    IngestJobsBatchRequest,
    IngestSkillItem,
)
from backend.app.services.retriever import BM25IndexManager, get_bm25_manager
from worker.pipelines.ingest_client import (
    IngestPushClient,
    IngestPushHTTPError,
    build_signed_ingest_headers,
)
from worker.run_batch import main as run_batch_cli_main

TEST_SECRET = "unit_test_hmac_secret_32_bytes_key"
FIXED_NOW_TS = 1_797_500_000


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "JSON"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT"


class _AsyncSqliteSessionAdapter:
    """Thin async wrapper around an in-memory SQLite Session for 100% offline ORM testing."""

    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    def add(self, instance: object) -> None:
        self._sync.add(instance)

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self._sync.execute(statement, *args, **kwargs)

    async def get(self, entity: Any, ident: Any) -> Any:
        return self._sync.get(entity, ident)

    async def flush(self) -> None:
        self._sync.flush()

    async def commit(self) -> None:
        self._sync.commit()

    async def rollback(self) -> None:
        self._sync.rollback()


def _unit_vec(seed_idx: int = 0) -> list[float]:
    vec = [0.0] * 1024
    vec[seed_idx % 1024] = 1.0
    return vec


def _sample_job_record(
    *,
    ext_id: str = "1262280",
    content_hash: str = "hash_v1_abcdef123456",
    title: str = "招聘 AI Infra 工程师",
    description: str = "精通 Python 与 LangGraph，负责分布式训练平台研发。",
    crawled_at_str: str = "2026-12-17T14:00:00+08:00",
    published_at_str: str = "2026-12-16T20:00:00+08:00",
    embedding_model: str = "BAAI/bge-m3",
    vec_idx: int = 0,
) -> IngestJobRecord:
    return IngestJobRecord(
        source_platform="v2ex_jobs",
        source_channel="jobs_api",
        external_job_id=ext_id,
        url=f"https://www.v2ex.com/t/{ext_id}",
        url_hash=f"urlhash_{ext_id}_12345678",
        raw_title=title,
        raw_content=description,
        raw_payload={"id": ext_id},
        content_hash=content_hash,
        published_at=datetime.fromisoformat(published_at_str),
        crawled_at=datetime.fromisoformat(crawled_at_str),
        title=title,
        source_type="single_job",
        extraction_status="extracted",
        company_name="星辰材料智能",
        city="上海",
        category="data_infra",
        degree_requirement="硕士及以上",
        graduation_cohort="2027届",
        salary_raw="25K-40K",
        quality_score=0.92,
        description_clean=description,
        description_chunks=[
            IngestChunkItem(chunk_id="c1", text=description),
        ],
        skills=[
            IngestSkillItem(
                raw_skill_name="Python",
                canonical_skill_name="Python",
                requirement_type="mandatory",
                evidence_quote="精通 Python",
                chunk_id="c1",
                start_offset=0,
                end_offset=9,
                verification_status="verified",
                verification_tier=1,
            )
        ],
        embeddings=[
            IngestEmbeddingItem(
                embedding_type="full",
                chunk_id="full",
                chunk_text=f"{title}\n{description}",
                embedding_model=embedding_model,
                vector=_unit_vec(vec_idx),
            )
        ],
    )


@pytest.fixture()
def ingest_test_env() -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    # Seed one canonical Skill to verify skill_id foreign-key resolution
    with SessionLocal() as seed_s:
        seed_s.add(
            Skill(
                canonical_name="Python",
                domain="computer_science",
                aliases=["python", "python3"],
                protect_in_tokenizer=True,
            )
        )
        seed_s.commit()

    clock_state = {"unix_ts": FIXED_NOW_TS, "mono": 1000.0}
    nonce_cache = BoundedTTLCache(
        maxsize=10000,
        ttl_seconds=300.0,
        clock=lambda: clock_state["mono"],
    )
    bm25_manager = BM25IndexManager()
    test_settings = Settings(
        INGEST_HMAC_SECRET=TEST_SECRET,
        INGEST_MAX_BATCH_SIZE=50,
        INGEST_MAX_BODY_BYTES=5 * 1024 * 1024,
        INGEST_TIMESTAMP_WINDOW_SECONDS=300,
    )

    async def _override_db():
        with SessionLocal() as sync_s:
            yield _AsyncSqliteSessionAdapter(sync_s)

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_nonce_cache] = lambda: nonce_cache
    app.dependency_overrides[get_current_unix_ts] = lambda: clock_state["unix_ts"]
    app.dependency_overrides[get_bm25_manager] = lambda: bm25_manager

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "SessionLocal": SessionLocal,
                "nonce_cache": nonce_cache,
                "bm25_manager": bm25_manager,
                "clock": clock_state,
                "settings": test_settings,
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _post_signed_batch(
    client: TestClient,
    payload: IngestJobsBatchRequest,
    *,
    secret: str = TEST_SECRET,
    timestamp: int = FIXED_NOW_TS,
    nonce: str | None = None,
) -> httpx.Response:
    raw_body = payload.model_dump_json().encode("utf-8")
    headers = build_signed_ingest_headers(
        secret,
        raw_body,
        timestamp=timestamp,
        nonce=nonce,
    )
    return client.post("/internal/ingest/jobs", content=raw_body, headers=headers)


def test_utc_normalization_on_ingest_schema() -> None:
    rec = _sample_job_record(
        crawled_at_str="2026-12-17T14:00:00+08:00",
        published_at_str="2026-12-17T06:00:00",  # naive -> assumed UTC
    )
    assert rec.crawled_at.tzinfo == timezone.utc
    assert rec.crawled_at.hour == 6  # 14:00+08:00 -> 06:00Z
    assert rec.published_at is not None
    assert rec.published_at.tzinfo == timezone.utc
    assert rec.published_at.hour == 6


def test_initial_insert_idempotent_replay_revectorize_and_version_bump(
    ingest_test_env: dict[str, Any],
) -> None:
    client: TestClient = ingest_test_env["client"]
    SessionLocal = ingest_test_env["SessionLocal"]
    bm25_manager: BM25IndexManager = ingest_test_env["bm25_manager"]

    # 1. Valid signed initial push
    batch1 = IngestJobsBatchRequest(
        jobs=[
            _sample_job_record(
                crawled_at_str="2026-12-17T14:00:00+08:00",
                embedding_model="BAAI/bge-m3",
            )
        ],
        checkpoint=IngestCheckpointUpdate(
            source_name="v2ex_jobs",
            channel="jobs_api",
            endpoint_url="https://www.v2ex.com/api/topics/show.json?node_name=jobs",
            etag='"etag-v1"',
            last_published_at=datetime.fromisoformat("2026-12-16T20:00:00+08:00"),
        ),
    )
    r1 = _post_signed_batch(client, batch1, nonce="nonce-step-1")
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    assert body1 == {
        "inserted": 1,
        "updated": 0,
        "unchanged": 0,
        "embeddings_upserted": 1,
        "checkpoint_updated": True,
        "bm25_refreshed": True,
        "bm25_index_version": "v1",
    }

    with SessionLocal() as s:
        job = s.execute(select(Job)).scalar_one()
        cp = s.execute(select(SourceCheckpoint)).scalar_one()
        skill_row = s.execute(select(JobSkill)).scalar_one()
        assert job.title == "招聘 AI Infra 工程师"
        assert job.quality_score == pytest.approx(0.92)
        assert cp.etag == '"etag-v1"'
        assert cp.last_success_at is not None
        assert skill_row.skill_id is not None  # Linked to seeded 'Python' Skill!
        first_active = job.last_verified_active_at

    # 2. Second push with identical content_hash & newer crawled_at (+30 min)
    batch2 = IngestJobsBatchRequest(
        jobs=[
            _sample_job_record(
                crawled_at_str="2026-12-17T14:30:00+08:00",
                embedding_model="BAAI/bge-m3",
            )
        ]
    )
    r2 = _post_signed_batch(client, batch2, nonce="nonce-step-2")
    assert r2.status_code == 200
    assert r2.json() == {
        "inserted": 0,
        "updated": 0,
        "unchanged": 1,
        "embeddings_upserted": 0,
        "checkpoint_updated": False,
        "bm25_refreshed": False,
        "bm25_index_version": "v1",
    }

    with SessionLocal() as s:
        versions = s.execute(select(JobVersion)).scalars().all()
        job = s.execute(select(Job)).scalar_one()
        assert len(versions) == 1
        assert job.last_verified_active_at != first_active

    # 3. Same content_hash pushing a new embedding model (Pro/BAAI/bge-m3)
    batch3 = IngestJobsBatchRequest(
        jobs=[
            _sample_job_record(
                crawled_at_str="2026-12-17T14:45:00+08:00",
                embedding_model="Pro/BAAI/bge-m3",
                vec_idx=7,
            )
        ]
    )
    r3 = _post_signed_batch(client, batch3, nonce="nonce-step-3")
    assert r3.status_code == 200
    assert r3.json()["unchanged"] == 1
    assert r3.json()["embeddings_upserted"] == 1
    assert r3.json()["bm25_refreshed"] is False

    with SessionLocal() as s:
        embs = s.execute(select(JobEmbedding)).scalars().all()
        assert sorted(e.model_name for e in embs) == ["BAAI/bge-m3", "Pro/BAAI/bge-m3"]

    # 4. Changed content_hash -> creates JobVersion v2, updates Job, refreshes BM25
    # Also verify old BM25JobIndex object is dereferenced & garbage collected!
    assert bm25_manager.current_index is not None
    weak_old_bm25 = weakref.ref(bm25_manager.current_index)

    batch4 = IngestJobsBatchRequest(
        jobs=[
            _sample_job_record(
                content_hash="hash_v2_updated_999999",
                title="招聘资深 AI Infra 架构师（急招）",
                description="精通 Python、C++ 与 BGE-M3 混合检索架构。",
                crawled_at_str="2026-12-17T15:00:00+08:00",
                embedding_model="Pro/BAAI/bge-m3",
                vec_idx=9,
            )
        ]
    )
    r4 = _post_signed_batch(client, batch4, nonce="nonce-step-4")
    assert r4.status_code == 200
    assert r4.json() == {
        "inserted": 0,
        "updated": 1,
        "unchanged": 0,
        "embeddings_upserted": 1,
        "checkpoint_updated": False,
        "bm25_refreshed": True,
        "bm25_index_version": "v2",
    }

    # Memory spike protection proof: previous BM25JobIndex has zero remaining references
    assert weak_old_bm25() is None
    assert bm25_manager.current_index is not None
    hits = bm25_manager.current_index.search("C++ BGE-M3", top_k=2)
    assert len(hits) == 1

    with SessionLocal() as s:
        sources = s.execute(select(JobSource)).scalars().all()
        versions = s.execute(
            select(JobVersion).order_by(JobVersion.version_no.asc())
        ).scalars().all()
        job = s.execute(select(Job)).scalar_one()
        assert len(sources) == 1
        assert [v.version_no for v in versions] == [1, 2]
        assert job.title == "招聘资深 AI Infra 架构师（急招）"


def test_auth_errors_replay_batch_limit_and_body_size_guards(
    ingest_test_env: dict[str, Any],
) -> None:
    client: TestClient = ingest_test_env["client"]
    nonce_cache: BoundedTTLCache = ingest_test_env["nonce_cache"]

    batch = IngestJobsBatchRequest(jobs=[_sample_job_record()])
    raw_body = batch.model_dump_json().encode("utf-8")

    # 1. Wrong signature -> 401 AND must NOT insert nonce into TTLCache
    bad_headers = build_signed_ingest_headers(
        "wrong_secret_key",
        raw_body,
        timestamp=FIXED_NOW_TS,
        nonce="clean-nonce-not-poisoned",
    )
    r_bad_sig = client.post("/internal/ingest/jobs", content=raw_body, headers=bad_headers)
    assert r_bad_sig.status_code == 401
    assert len(nonce_cache) == 0

    # 2. Out-of-window timestamp (±300s) -> 401 AND must NOT insert nonce into TTLCache
    expired_headers = build_signed_ingest_headers(
        TEST_SECRET,
        raw_body,
        timestamp=FIXED_NOW_TS - 301,
        nonce="clean-nonce-not-poisoned",
    )
    r_expired = client.post(
        "/internal/ingest/jobs", content=raw_body, headers=expired_headers
    )
    assert r_expired.status_code == 401
    assert len(nonce_cache) == 0

    # 3. Valid request with "clean-nonce-not-poisoned" succeeds, then exact replay -> 409
    good_headers = build_signed_ingest_headers(
        TEST_SECRET,
        raw_body,
        timestamp=FIXED_NOW_TS,
        nonce="clean-nonce-not-poisoned",
    )
    r_ok = client.post("/internal/ingest/jobs", content=raw_body, headers=good_headers)
    assert r_ok.status_code == 200
    assert len(nonce_cache) == 1

    r_replay = client.post("/internal/ingest/jobs", content=raw_body, headers=good_headers)
    assert r_replay.status_code == 409

    # 4. Batch size > 50 -> 422
    oversized_batch = IngestJobsBatchRequest(
        jobs=[_sample_job_record(ext_id=f"job-{i}") for i in range(51)]
    )
    r_422 = _post_signed_batch(client, oversized_batch, nonce="nonce-batch-51")
    assert r_422.status_code == 422

    # 5. Body size > limit -> 413 (override max_body_bytes to 1024 bytes to test fast rejection)
    small_limit_settings = Settings(
        INGEST_HMAC_SECRET=TEST_SECRET,
        INGEST_MAX_BATCH_SIZE=50,
        INGEST_MAX_BODY_BYTES=512,
        INGEST_TIMESTAMP_WINDOW_SECONDS=300,
    )
    app.dependency_overrides[get_settings] = lambda: small_limit_settings
    r_413 = _post_signed_batch(client, batch, nonce="nonce-body-too-large")
    assert r_413.status_code == 413


def test_worker_ingest_client_batching_backoff_retry_and_4xx_fast_fail() -> None:
    jobs = [_sample_job_record(ext_id=f"ext-{i}") for i in range(55)]
    cp = IngestCheckpointUpdate(
        source_name="v2ex_jobs",
        channel="jobs_api",
        endpoint_url="https://www.v2ex.com/api/topics/show.json?node_name=jobs",
    )

    sleeps: list[float] = []
    call_counter = {"count": 0}
    seen_batch_counts: list[tuple[int, bool]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        call_counter["count"] += 1
        # Simulate transient 503 on very first request -> client should retry
        if call_counter["count"] == 1:
            return httpx.Response(503, text="Service Unavailable")
        payload = json.loads(request.content.decode("utf-8"))
        cnt = len(payload["jobs"])
        has_cp = payload.get("checkpoint") is not None
        seen_batch_counts.append((cnt, has_cp))
        return httpx.Response(
            200,
            json={
                "inserted": cnt,
                "updated": 0,
                "unchanged": 0,
                "embeddings_upserted": cnt,
                "checkpoint_updated": has_cp,
                "bm25_refreshed": True,
                "bm25_index_version": "v1",
            },
        )

    transport = httpx.MockTransport(_mock_handler)
    with httpx.Client(transport=transport) as mock_http:
        push_client = IngestPushClient(
            endpoint_url="https://jobpilot.example.com/internal/ingest/jobs",
            hmac_secret=TEST_SECRET,
            batch_size=50,
            max_retries=2,
            backoff_base_seconds=0.25,
            http_client=mock_http,
            sleep_fn=sleeps.append,
            clock_fn=lambda: FIXED_NOW_TS,
        )
        responses = push_client.push_jobs(jobs, checkpoint=cp)

    # 55 jobs split into 50 (no checkpoint) + 5 (with checkpoint); 1 retry on batch 1 -> 3 total calls
    assert call_counter["count"] == 3
    assert sleeps == [0.25]
    assert seen_batch_counts == [(50, False), (5, True)]
    summary = push_client.summarize_responses(responses)
    assert summary["inserted"] == 55
    assert summary["checkpoint_updated"] is True

    # Verify 4xx fails fast with ZERO retries
    calls_4xx = {"count": 0}

    def _handler_401(_req: httpx.Request) -> httpx.Response:
        calls_4xx["count"] += 1
        return httpx.Response(401, text="Unauthorized")

    with httpx.Client(transport=httpx.MockTransport(_handler_401)) as http_401:
        client_401 = IngestPushClient(
            endpoint_url="https://jobpilot.example.com/internal/ingest/jobs",
            hmac_secret=TEST_SECRET,
            http_client=http_401,
            sleep_fn=lambda _: None,
        )
        with pytest.raises(IngestPushHTTPError) as exc_info:
            client_401.push_jobs(jobs[:2])
        assert exc_info.value.status_code == 401
        assert calls_4xx["count"] == 1


def test_worker_run_batch_cli_dry_run(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    sample_file = tmp_path / "mini_samples.json"
    sample_file.write_text(
        json.dumps(
            [
                {
                    "source_name": "v2ex_jobs",
                    "external_job_id": "999001",
                    "title": "Python 后端研发实习生",
                    "url": "https://www.v2ex.com/t/999001",
                    "content": "熟悉 FastAPI 与 PostgreSQL。",
                    "created_iso": "2026-12-17T02:00:00+00:00",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc = run_batch_cli_main(
        [
            "--input-file",
            str(sample_file),
            "--batch-size",
            "10",
            "--secret",
            TEST_SECRET,
            "--dry-run",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "dry_run"
    assert out["total_records_prepared"] == 1
    assert out["batches"][0]["signature_self_verified"] is True
