"""Offline unit tests for Phase 4B External Stateless Worker modules.

Covers:
1. Three unified scrapers (SWU NCSS JSONP, SWU Campus Asia/Shanghai->UTC,
   and V2EX ETag 304 zero-parse short-circuit).
2. Empty-text / poster-only short-circuit (`skipped_no_text`, zero LLM/Embedding calls).
3. LangGraph classified bounded self-correction (max 2 retries):
   - Error Type B targeted feedback recovery on attempt 2
   - Exhausting max 2 retries safely degrades hard requirements to `unknown`
4. Multi-stage deduplicator hard negative tests (never merge differing
   city / graduation_cohort / recruitment_batch).
5. Quality score Q boundaries, reliability ordering, and Asia/Shanghai natural-day
   midnight boundary calculation.
6. End-to-end offline CLI `--provider mock --dry-run` pipeline verification.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from worker.extractors.jd_extractor import LLMCallResult, build_jd_extraction_graph
from worker.pipelines.dedup import DedupCandidate, MultiStageDeduplicator
from worker.pipelines.quality import compute_freshness_shanghai, compute_quality_score
from worker.run_batch import (
    MockEmbeddingProvider,
    MockLLMProvider,
    OpenAICompatibleEmbeddingProvider,
    main as run_batch_main,
    process_raw_payload,
)
from worker.scrapers import (
    RawJobPayload,
    SwuCampusScraper,
    SwuNcssInternshipsScraper,
    V2exJobsScraper,
)


def test_three_scrapers_utc_normalization_jsonp_and_v2ex_304_short_circuit() -> None:
    # 1. SWU NCSS JSONP parsing + UTC conversion
    jsonp_body = (
        'jQueryJobPilot({"flag":true,"data":{"list":[{'
        '"jobId":"K1jfeRJDGYXX",'
        '"jobName":"AI 算法实习生",'
        '"corpName":"重庆星辰科技有限公司",'
        '"areaName":"重庆",'
        '"degreeName":"本科及以上",'
        '"lowMonthPay":"5.0",'
        '"highMonthPay":"6.0",'
        '"property":"民营企业",'
        '"primaryIndustryName":"软件服务",'
        '"publishDate":"2026-12-17 10:30:00"'
        "}]}});"
    )
    ncss_scraper = SwuNcssInternshipsScraper()
    ncss_items = ncss_scraper.parse_response_text(
        jsonp_body, crawled_at=datetime(2026, 12, 17, 4, 0, 0, tzinfo=timezone.utc)
    )
    assert len(ncss_items) == 1
    assert ncss_items[0].source_platform == "swu_ncss"
    assert ncss_items[0].salary_raw == "5K-6K"
    assert ncss_items[0].employment_type == "intern"
    assert ncss_items[0].published_at == datetime(2026, 12, 17, 2, 30, 0, tzinfo=timezone.utc)

    # 2. SWU Campus Asia/Shanghai -> UTC conversion
    swu_scraper = SwuCampusScraper(detail_delay_seconds=0.0)
    swu_utc = swu_scraper.parse_datetime_str("2026-12-16 20:11:02")
    assert swu_utc == datetime(2026, 12, 16, 12, 11, 2, tzinfo=timezone.utc)

    # 3. V2EX 304 Not Modified zero-parse short-circuit (invalid JSON body must NOT be parsed)
    def _v2ex_304_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("If-None-Match") == '"v2ex-etag-999"'
        return httpx.Response(
            304,
            content=b"NOT_JSON_SHOULD_NOT_BE_PARSED",
            headers={"ETag": '"v2ex-etag-999"'},
        )

    v2ex_scraper = V2exJobsScraper()
    with httpx.Client(transport=httpx.MockTransport(_v2ex_304_handler)) as mock_http:
        res = v2ex_scraper.fetch(etag='"v2ex-etag-999"', client=mock_http)
    assert res.not_modified is True
    assert res.items == []
    assert res.status == "not_modified_304"


def test_poster_only_empty_html_short_circuits_llm_and_embedding() -> None:
    raw = RawJobPayload(
        source_platform="swu_cqbys",
        source_channel="swu_campus",
        source_type="campus_announcement",
        external_job_id="741098",
        url="https://swu.cqbys.com/campus/view/id/741098",
        raw_title="湖南军信环保股份有限公司2027届秋季招聘",
        raw_content='<div><img src="/uploads/poster_2027.jpg" alt="海报" /></div>',
        content_is_html=True,
        published_at=datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc),
        crawled_at=datetime(2026, 12, 17, 6, 0, 0, tzinfo=timezone.utc),
    )

    mock_llm = MockLLMProvider()
    mock_emb = MockEmbeddingProvider()
    graph = build_jd_extraction_graph(mock_llm, max_retries=2)

    record, decision = process_raw_payload(
        raw,
        extraction_graph=graph,
        embedding_provider=mock_emb,
    )

    assert record.extraction_status == "skipped_no_text"
    assert record.description_chunks == []
    assert record.embeddings == []
    assert mock_llm.calls == 0
    assert mock_emb.calls == 0
    assert decision.verdict == "new_job"
    assert record.quality_score is not None and 0.0 <= record.quality_score <= 1.0


class _ScriptedLLMProvider:
    def __init__(self, payloads: list[dict[str, Any]]) -> None:
        self._payloads = list(payloads)
        self.user_prompts: list[str] = []
        self.model = "scripted-offline-llm"

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        del system_prompt, json_schema
        self.user_prompts.append(user_prompt)
        return LLMCallResult(
            raw_text=json.dumps(self._payloads.pop(0), ensure_ascii=False),
            model_name=self.model,
            prompt_tokens=100,
            completion_tokens=60,
            latency_ms=2,
        )


def test_langgraph_type_b_targeted_self_correction_success_and_unknown_degradation() -> None:
    chunks = [
        {"chunk_id": "c1", "text": "任职要求：2027届本科及以上学历，精通 Python。"}
    ]

    hallucinated_payload = {
        "company_name": None,
        "city": None,
        "category": "software_engineering",
        "recruitment_batch": "秋招",
        "salary_raw": None,
        "skills": [
            {
                "skill_name": "Python",
                "requirement_type": "mandatory",
                "source_chunk_id": "c1",
                "quote": "精通 Python",
            }
        ],
        "hard_requirements": {
            "degree": {
                "value": "本科及以上",
                "source_chunk_id": "c1",
                "quote": "要求全日制本科文凭",  # Hallucinated quote (not in c1)
            },
            "graduation_cohort": {
                "value": "2027届",
                "source_chunk_id": "c1",
                "quote": "2027届",
            },
            "min_internship_months": None,
        },
    }
    corrected_payload = {
        **hallucinated_payload,
        "hard_requirements": {
            "degree": {
                "value": "本科及以上",
                "source_chunk_id": "c1",
                "quote": "本科及以上学历",  # Corrected verbatim quote
            },
            "graduation_cohort": {
                "value": "2027届",
                "source_chunk_id": "c1",
                "quote": "2027届",
            },
            "min_internship_months": None,
        },
    }

    # Case 3a: Type B error on attempt 1 -> targeted feedback -> verified on attempt 2
    llm_recover = _ScriptedLLMProvider([hallucinated_payload, corrected_payload])
    graph_recover = build_jd_extraction_graph(llm_recover, max_retries=2)
    out_recover = graph_recover.invoke({"chunks": chunks})

    assert out_recover["extraction_status"] == "extracted"
    assert out_recover["attempts"] == 2
    assert out_recover["retry_count"] == 1
    assert "hard_requirements.degree" in llm_recover.user_prompts[1]
    assert "要求全日制本科文凭" in llm_recover.user_prompts[1]
    assert "c1" in llm_recover.user_prompts[1]

    verified_ok = out_recover["verified_result"]
    assert verified_ok is not None
    assert verified_ok.hard_requirements.degree is not None
    assert verified_ok.hard_requirements.degree.gate_status == "verified"
    assert verified_ok.hard_requirements.degree.effective_value == "本科及以上"
    assert verified_ok.degraded_hard_requirements == []

    # Case 3b: Persistent Type B error hits max_retries=2 (3 calls total) -> safe degradation to `unknown`
    llm_exhaust = _ScriptedLLMProvider(
        [hallucinated_payload, hallucinated_payload, hallucinated_payload]
    )
    graph_exhaust = build_jd_extraction_graph(llm_exhaust, max_retries=2)
    out_exhaust = graph_exhaust.invoke({"chunks": chunks})

    assert out_exhaust["extraction_status"] == "extracted"
    assert out_exhaust["attempts"] == 3
    assert out_exhaust["retry_count"] == 2
    verified_deg = out_exhaust["verified_result"]
    assert verified_deg is not None
    deg_req = verified_deg.hard_requirements.degree
    assert deg_req is not None
    assert deg_req.evidence.status == "unverified"
    assert deg_req.effective_value is None
    assert deg_req.gate_status == "unknown"
    assert deg_req.gate_value == "unknown"
    assert "degree" in verified_deg.degraded_hard_requirements


def test_dedup_hard_distinguishing_keys_never_merge_negative_pairs() -> None:
    dedup = MultiStageDeduplicator()
    base_existing = DedupCandidate(
        job_id="job-base-1",
        source_platform="swu_cqbys",
        external_job_id="1001",
        url_hash="urlhash_1001",
        title="后端研发工程师",
        company_name="星辰智能科技有限公司",
        city="重庆",
        graduation_cohort="2027届",
        recruitment_batch="秋招",
        skills=("Python", "FastAPI", "PostgreSQL"),
    )

    # Hard negative 1: same company & title, different city
    diff_city = DedupCandidate(
        job_id="job-in-city",
        source_platform="v2ex_jobs",
        external_job_id="2001",
        url_hash="urlhash_2001",
        title="后端研发工程师",
        company_name="星辰智能",
        city="上海",
        graduation_cohort="2027届",
        recruitment_batch="秋招",
        skills=("Python", "FastAPI", "PostgreSQL"),
    )
    d_city = dedup.evaluate(diff_city, [base_existing])
    assert d_city.verdict == "new_job"
    assert d_city.reason == "hard_key_mismatch:city"

    # Hard negative 2: same company & city, different graduation_cohort
    diff_cohort = DedupCandidate(
        job_id="job-in-cohort",
        source_platform="v2ex_jobs",
        external_job_id="2002",
        url_hash="urlhash_2002",
        title="后端研发工程师",
        company_name="星辰智能",
        city="重庆",
        graduation_cohort="2026届",
        recruitment_batch="秋招",
        skills=("Python", "FastAPI", "PostgreSQL"),
    )
    d_cohort = dedup.evaluate(diff_cohort, [base_existing])
    assert d_cohort.verdict == "new_job"
    assert d_cohort.reason == "hard_key_mismatch:graduation_cohort"

    # Hard negative 3: same company & city & cohort, different recruitment_batch
    diff_batch = DedupCandidate(
        job_id="job-in-batch",
        source_platform="v2ex_jobs",
        external_job_id="2003",
        url_hash="urlhash_2003",
        title="后端研发工程师",
        company_name="星辰智能",
        city="重庆",
        graduation_cohort="2027届",
        recruitment_batch="暑期实习",
        skills=("Python", "FastAPI", "PostgreSQL"),
    )
    d_batch = dedup.evaluate(diff_batch, [base_existing])
    assert d_batch.verdict == "new_job"
    assert d_batch.reason == "hard_key_mismatch:recruitment_batch"

    # Positive cross-source match: all hard keys align + normalized company & skills match
    same_job_other_source = DedupCandidate(
        job_id="job-in-dup",
        source_platform="v2ex_jobs",
        external_job_id="2004",
        url_hash="urlhash_2004",
        title="后端研发工程师",
        company_name="星辰智能",
        city="重庆市",
        graduation_cohort="27届",
        recruitment_batch="2027秋招",
        skills=("Python", "FastAPI", "PostgreSQL"),
    )
    d_dup = dedup.evaluate(same_job_other_source, [base_existing])
    assert d_dup.verdict == "duplicate"
    assert d_dup.matched_job_id == "job-base-1"


def test_quality_score_boundaries_and_shanghai_midnight_freshness() -> None:
    # Midnight Asia/Shanghai boundary test:
    # 2026-12-16T15:30:00Z == 2026-12-16 23:30:00+08:00 (Dec 16 in Shanghai)
    # 2026-12-16T16:30:00Z == 2026-12-17 00:30:00+08:00 (Dec 17 in Shanghai)
    pub_utc = datetime(2026, 12, 16, 15, 30, 0, tzinfo=timezone.utc)
    now_utc = datetime(2026, 12, 16, 16, 30, 0, tzinfo=timezone.utc)
    f_score, days_old = compute_freshness_shanghai(pub_utc, now=now_utc)
    assert days_old == 1
    assert 0.9 < f_score < 1.0

    q_swu = compute_quality_score(
        source_platform="swu_cqbys",
        title="AI 后端工程师",
        company_name="中核霞浦核电有限公司",
        city="宁德",
        category="software_engineering",
        salary_raw="15K-20K",
        degree_requirement="本科及以上",
        graduation_cohort="2027届",
        chunks=[{"chunk_id": "c1", "text": "test"}],
        skills=[{"skill": "Python"}],
        extraction_status="extracted",
        verified_count=3,
        needs_review_count=0,
        unverified_count=0,
        published_at=now_utc,
        now=now_utc,
    )
    q_v2ex = compute_quality_score(
        source_platform="v2ex_jobs",
        title="AI 后端工程师",
        company_name="中核霞浦核电有限公司",
        city="宁德",
        category="software_engineering",
        salary_raw="15K-20K",
        degree_requirement="本科及以上",
        graduation_cohort="2027届",
        chunks=[{"chunk_id": "c1", "text": "test"}],
        skills=[{"skill": "Python"}],
        extraction_status="extracted",
        verified_count=3,
        needs_review_count=0,
        unverified_count=0,
        published_at=now_utc,
        now=now_utc,
    )
    assert 0.0 <= q_swu.quality_score <= 1.0
    assert q_swu.completeness == 1.0
    assert q_swu.verifiability == 1.0
    assert q_swu.freshness == 1.0
    assert q_swu.reliability > q_v2ex.reliability
    assert q_swu.quality_score > q_v2ex.quality_score


def test_worker_run_batch_full_offline_mock_pipeline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sample_file = tmp_path / "phase4b_samples.json"
    sample_file.write_text(
        json.dumps(
            [
                {
                    "source_name": "swu_cqbys",
                    "channel": "swu_campus",
                    "external_job_id": "88001",
                    "title": "Python 后端校招",
                    "url": "https://swu.cqbys.com/campus/view/id/88001",
                    "content": "<h1>面向2027届本科及以上毕业生</h1><p>精通 Python 与 PostgreSQL。</p>",
                    "content_is_html": True,
                    "published_at_raw": "2026-12-17 09:00:00",
                },
                {
                    "source_name": "swu_cqbys",
                    "channel": "swu_campus",
                    "external_job_id": "88002",
                    "title": "纯图片招聘海报",
                    "url": "https://swu.cqbys.com/campus/view/id/88002",
                    "content": '<div><img src="poster.png"/></div>',
                    "content_is_html": True,
                    "published_at_raw": "2026-12-17 09:00:00",
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rc = run_batch_main(
        [
            "--input-file",
            str(sample_file),
            "--provider",
            "mock",
            "--batch-size",
            "10",
            "--dry-run",
        ]
    )
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["mode"] == "dry_run"
    assert summary["provider"] == "mock"
    assert summary["total_records_prepared"] == 2
    assert summary["skipped_no_text_count"] == 1
    assert summary["batches"][0]["signature_self_verified"] is True
    assert all(0.0 <= q <= 1.0 for q in summary["quality_scores"])


def test_worker_openai_embedding_provider_sends_dimensions_for_qwen3_8b() -> None:
    seen_payloads: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": i, "embedding": [0.01] * 1024}
                    for i in range(len(body["input"]))
                ],
                "usage": {"prompt_tokens": 10, "total_tokens": 10},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        provider = OpenAICompatibleEmbeddingProvider(
            api_key="test-key",
            base_url="https://api.siliconflow.cn/v1",
            model="Qwen/Qwen3-Embedding-8B",
            expected_dim=1024,
            http_client=http,
        )
        vecs = provider.embed_texts(["Python 后端工程师岗位 JD"])

    assert len(vecs) == 1
    assert len(vecs[0]) == 1024
    assert seen_payloads[0]["model"] == "Qwen/Qwen3-Embedding-8B"
    assert seen_payloads[0]["dimensions"] == 1024
    assert not seen_payloads[0]["input"][0].startswith("Instruct: ")


def test_worker_openai_embedding_provider_omits_dimensions_for_bge_m3_and_rejects_mismatch() -> None:
    seen_payloads: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        dim = 1024 if len(seen_payloads) == 1 else 4096
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [0.02] * dim}],
                "usage": {"prompt_tokens": 5, "total_tokens": 5},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http:
        provider = OpenAICompatibleEmbeddingProvider(
            api_key="test-key",
            base_url="https://api.siliconflow.cn/v1",
            model="BAAI/bge-m3",
            expected_dim=1024,
            http_client=http,
        )
        vecs = provider.embed_texts(["软件开发实习"])
        assert len(vecs) == 1 and len(vecs[0]) == 1024
        assert "dimensions" not in seen_payloads[0]

        with pytest.raises(ValueError, match="4096"):
            provider.embed_texts(["维度不匹配校验"])
