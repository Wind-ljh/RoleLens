#!/usr/bin/env python3
"""Stateless External Worker Batch CLI (Local / GCP CPU VM / GitHub Actions).

Full Pipeline:
  Scraper (or raw sample)
    -> Block-aware Clean & Immutable Chunk
    -> Empty-text short-circuit (`skipped_no_text`, skips LLM & Embedding)
    -> LangGraph Extraction (max 2 bounded classified self-corrections)
    -> Deterministic 3-Tier EvidenceVerifier
    -> Multi-Stage Deduplicator (with hard distinguishing-key guards)
    -> Data Quality Score Q (Asia/Shanghai calendar-day freshness)
    -> 1024-d Embedding Provider
    -> HMAC-SHA256 Signed Push (`IngestPushClient`)

Usage examples:
  # 1. Offline full-pipeline dry-run with Mock LLM & Mock 1024-d Embedding
  python -m worker.run_batch --source swu --limit 3 --provider mock --dry-run

  # 2. Legacy lightweight dry-run (no LLM/Embedding)
  python -m worker.run_batch --source all --dry-run

  # 3. Live scrape + external OpenAI-compatible APIs + signed push
  python -m worker.run_batch --source all --live-scrape --provider openai
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.api.internal_ingest import compute_ingest_hmac_hex  # noqa: E402
from backend.app.core.config import get_settings  # noqa: E402
from backend.app.schemas.extraction import (  # noqa: E402
    VerifiedJDExtractionResult,
)
from backend.app.schemas.ingest import (  # noqa: E402
    IngestCheckpointUpdate,
    IngestChunkItem,
    IngestEmbeddingItem,
    IngestJobRecord,
    IngestSkillItem,
)
from backend.app.services.embedding_client import (  # noqa: E402
    UnifiedEmbeddingClient,
    build_model_spec,
)
from backend.app.services.retriever import EmbeddingProvider  # noqa: E402
from worker.extractors.jd_extractor import (  # noqa: E402
    LLMCallResult,
    OpenAICompatibleLLMProvider,
    StructuredLLMProvider,
    build_jd_extraction_graph,
)
from worker.pipelines.chunker import build_description_chunks  # noqa: E402
from worker.pipelines.cleaner import clean_html_to_text, clean_plain_text  # noqa: E402
from worker.pipelines.dedup import (  # noqa: E402
    DedupCandidate,
    DedupDecision,
    MultiStageDeduplicator,
)
from worker.pipelines.incremental import compute_content_hash, compute_url_hash  # noqa: E402
from worker.pipelines.ingest_client import IngestPushClient  # noqa: E402
from worker.pipelines.quality import compute_quality_score, is_quality_acceptable  # noqa: E402
from worker.pipelines.rule_extractor import extract_with_rules  # noqa: E402
from worker.scrapers import (  # noqa: E402
    BaseScraper,
    IguopinScraper,
    MeituanCampusScraper,
    NcssNationalScraper,
    RawJobPayload,
    SwuCampusScraper,
    SwuNcssInternshipsScraper,
    V2exJobsScraper,
    build_university_scrapers,
)

RAW_SAMPLES_DIR = REPO_ROOT / "data" / "raw_samples"
DEFAULT_STATE_FILE = REPO_ROOT / "data" / "worker_resume_state.json"
CHINA_TZ = timezone(timedelta(hours=8))
DEFAULT_SKILL_TAXONOMY = REPO_ROOT / "config" / "skill_taxonomy.json"


class OpenAICompatibleEmbeddingProvider:
    """External OpenAI-compatible 1024-d Embedding client aligned with UnifiedEmbeddingClient.

    Explicitly sends `dimensions` (e.g. 1024) for models that require it such as
    `Qwen/Qwen3-Embedding-8B`, omits it for fixed-dim models like `BAAI/bge-m3`,
    and strictly forbids silent truncation via `DimensionMismatchError`.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str = "Qwen/Qwen3-Embedding-8B",
        expected_dim: int = 1024,
        timeout: float = 30.0,
        http_client: Any | None = None,
    ) -> None:
        self.model = model
        self.expected_dim = expected_dim
        spec = build_model_spec(model)
        self.send_dimensions = spec.send_dimensions
        self._client = UnifiedEmbeddingClient(
            api_key=api_key,
            base_url=base_url,
            model=spec.model_name,
            expected_dim=expected_dim,
            send_dimensions=spec.send_dimensions,
            query_instruction=spec.query_instruction,
            timeout_seconds=timeout,
            max_retries=2,
            retry_base_seconds=0.5,
            http_client=http_client,
        )

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._client.embed_texts(texts)


class MockEmbeddingProvider:
    """Deterministic offline 1024-d unit vector generator for dry-run and pytest."""

    def __init__(self, model: str = "BAAI/bge-m3", dim: int = 1024) -> None:
        self.model = model
        self.dim = dim
        self.calls = 0

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            for idx in range(8):
                bucket = int.from_bytes(digest[idx * 2 : idx * 2 + 2], "big") % self.dim
                vec[bucket] += 1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([round(v / norm, 6) for v in vec])
        return out


class MockLLMProvider:
    """Deterministic offline structured LLM provider extracting verbatim chunk quotes."""

    def __init__(self, taxonomy_path: Path = DEFAULT_SKILL_TAXONOMY) -> None:
        self.model = "mock-jd-extractor-v1"
        self.calls = 0
        self._skill_terms: list[str] = ["Python", "PostgreSQL", "FastAPI", "LangGraph", "C++"]
        if taxonomy_path.exists():
            data = json.loads(taxonomy_path.read_text(encoding="utf-8"))
            loaded = [str(s["canonical"]) for s in data.get("skills", []) if s.get("canonical")]
            if loaded:
                self._skill_terms = loaded

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        del system_prompt, json_schema
        self.calls += 1
        body_match = re.search(
            r"<untrusted_jd_content>\s*(.*?)\s*</untrusted_jd_content>",
            user_prompt,
            re.DOTALL,
        )
        content_block = body_match.group(1) if body_match else ""
        chunks: list[tuple[str, str]] = []
        for line in content_block.splitlines():
            m = re.match(r"^\[(c\d+)\]\s+(.*)$", line.strip())
            if m:
                chunks.append((m.group(1), m.group(2)))

        skills: list[dict[str, Any]] = []
        seen_skills: set[str] = set()
        degree_obj: dict[str, Any] | None = None
        cohort_obj: dict[str, Any] | None = None

        for cid, text in chunks:
            for term in self._skill_terms:
                if term in seen_skills:
                    continue
                pos = text.find(term)
                if pos != -1:
                    seen_skills.add(term)
                    skills.append(
                        {
                            "skill_name": term,
                            "requirement_type": "mandatory",
                            "source_chunk_id": cid,
                            "quote": term,
                        }
                    )
            if degree_obj is None:
                m_deg = re.search(r"(本科及以上|硕士及以上|博士研究生|专科及以上|本科|硕士)", text)
                if m_deg:
                    degree_obj = {
                        "value": m_deg.group(1),
                        "source_chunk_id": cid,
                        "quote": m_deg.group(1),
                    }
            if cohort_obj is None:
                m_coh = re.search(r"(20\d{2}\s*届|\d{2}\s*届)", text)
                if m_coh:
                    cohort_obj = {
                        "value": m_coh.group(1),
                        "source_chunk_id": cid,
                        "quote": m_coh.group(1),
                    }

        payload = {
            "company_name": None,
            "city": None,
            "category": None,
            "recruitment_batch": None,
            "salary_raw": None,
            "skills": skills[:8],
            "hard_requirements": {
                "degree": degree_obj,
                "graduation_cohort": cohort_obj,
                "min_internship_months": None,
            },
        }
        return LLMCallResult(
            raw_text=json.dumps(payload, ensure_ascii=False),
            model_name=self.model,
            prompt_tokens=64,
            completion_tokens=48,
            latency_ms=1,
        )


def _parse_published_utc(item: dict[str, Any]) -> datetime | None:
    if item.get("created_iso"):
        try:
            dt = datetime.fromisoformat(str(item["created_iso"]))
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        except ValueError:
            pass
    if isinstance(item.get("created"), (int, float)):
        return datetime.fromtimestamp(float(item["created"]), tz=timezone.utc)

    raw_swu = str(item.get("published_at_raw") or "").replace("发布", "").strip()
    if raw_swu:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(raw_swu, fmt).replace(tzinfo=CHINA_TZ).astimezone(
                    timezone.utc
                )
            except ValueError:
                continue
    return None


def sample_dict_to_raw_payload(
    sample: dict[str, Any],
    *,
    crawled_at_utc: datetime,
) -> RawJobPayload:
    source_platform = str(sample.get("source_name") or "unknown_source")
    if source_platform == "swu_cqbys":
        source_channel = str(sample.get("channel") or "swu_campus")
        source_type: Literal["single_job", "campus_announcement"] = "campus_announcement"
    else:
        node = sample.get("node") or {}
        source_channel = str(sample.get("channel") or node.get("name") or "jobs_api")
        source_type = "single_job"

    url = str(sample["url"])
    ext_id = str(
        sample.get("external_job_id")
        or hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    )
    return RawJobPayload(
        source_platform=source_platform,
        source_channel=source_channel,
        source_type=source_type,
        external_job_id=ext_id,
        url=url,
        raw_title=str(sample["title"]),
        raw_content=str(sample.get("content") or ""),
        published_at=_parse_published_utc(sample),
        crawled_at=crawled_at_utc,
        content_is_html=bool(sample.get("content_is_html", False)),
        company_name=sample.get("company"),
        city=sample.get("location_raw"),
        salary_raw=sample.get("salary_raw"),
        degree_requirement=sample.get("degree_raw"),
        raw_payload=sample,
    )


def process_raw_payload(
    raw: RawJobPayload,
    *,
    extraction_graph: Any | None = None,
    use_rule_extractor: bool = False,
    embedding_provider: EmbeddingProvider | None = None,
    embedding_model: str = "BAAI/bge-m3",
    deduplicator: MultiStageDeduplicator | None = None,
    existing_candidates: Sequence[DedupCandidate] = (),
    now_utc: datetime | None = None,
) -> tuple[IngestJobRecord, DedupDecision]:
    """Run full stateless Worker processing on one RawJobPayload.

    Pipeline:
      Clean -> Chunk -> Empty-Text Short-Circuit -> LangGraph Extract + Verify
      -> Dedup Evaluation -> Quality Score Q -> 1024-d Embedding -> IngestJobRecord
    """
    clean_title = " ".join(raw.raw_title.split())
    clean_desc = (
        clean_html_to_text(raw.raw_content)
        if raw.content_is_html
        else clean_plain_text(raw.raw_content)
    )
    chunks_tuple = build_description_chunks(clean_desc)
    chunks_items = [
        IngestChunkItem(chunk_id=c.chunk_id, text=c.text)
        for c in chunks_tuple
        if c.text
    ]
    chunks_dicts = [{"chunk_id": c.chunk_id, "text": c.text} for c in chunks_items]

    url_hash = compute_url_hash(raw.url)
    content_hash = compute_content_hash(raw.raw_content)

    dedup = deduplicator or MultiStageDeduplicator()

    # Empty-text / poster-only announcement short-circuit (zero LLM / Embedding spend)
    if len(chunks_items) == 0:
        quality = compute_quality_score(
            source_platform=raw.source_platform,
            title=clean_title,
            company_name=raw.company_name,
            city=raw.city,
            category=None,
            salary_raw=raw.salary_raw,
            degree_requirement=raw.degree_requirement,
            graduation_cohort=None,
            chunks=[],
            skills=[],
            extraction_status="skipped_no_text",
            published_at=raw.published_at,
            now=now_utc or raw.crawled_at,
        )
        dedup_decision = dedup.evaluate(
            DedupCandidate(
                job_id=f"{raw.source_platform}:{raw.external_job_id}",
                source_platform=raw.source_platform,
                external_job_id=raw.external_job_id,
                url_hash=url_hash,
                title=clean_title,
                company_name=raw.company_name,
                city=raw.city,
            ),
            existing_candidates,
        )
        return (
            IngestJobRecord(
                source_platform=raw.source_platform,
                source_channel=raw.source_channel,
                external_job_id=raw.external_job_id,
                url=raw.url,
                url_hash=url_hash,
                raw_title=raw.raw_title,
                raw_content=raw.raw_content,
                raw_payload=raw.raw_payload,
                content_hash=content_hash,
                published_at=raw.published_at,
                crawled_at=raw.crawled_at,
                title=clean_title,
                source_type=raw.source_type,
                extraction_status="skipped_no_text",
                company_name=raw.company_name,
                city=raw.city,
                category=None,
                employment_type=raw.employment_type,
                degree_requirement=raw.degree_requirement,
                salary_raw=raw.salary_raw,
                quality_score=quality.quality_score,
                description_clean=clean_desc,
                description_chunks=[],
                extracted_payload={"short_circuited": "empty_text"},
                skills=[],
                embeddings=[],
            ),
            dedup_decision,
        )

    # Optional LangGraph structured extraction OR deterministic all-major rule extractor
    extraction_status: Literal["pending", "extracted", "failed"] = "pending"
    verified: VerifiedJDExtractionResult | None = None
    extracted_payload_dict: dict[str, Any] | None = None
    ingest_skills: list[IngestSkillItem] = []
    verified_cnt = 0
    needs_review_cnt = 0
    unverified_cnt = 0

    company_name = raw.company_name
    city = raw.city
    category: str | None = None
    recruitment_batch: str | None = None
    salary_raw = raw.salary_raw
    salary_min: int | None = None
    salary_max: int | None = None
    degree_req = raw.degree_requirement
    graduation_cohort: str | None = None
    is_structured_list = bool((raw.raw_payload or {}).get("structured_list_record", False))

    if extraction_graph is not None:
        graph_out = extraction_graph.invoke({"chunks": chunks_dicts})
        extraction_status = graph_out.get("extraction_status", "failed")
        verified = graph_out.get("verified_result")
        if verified is not None:
            company_name = verified.company_name or company_name
            city = verified.city or city
            category = verified.category
            recruitment_batch = verified.recruitment_batch
            salary_raw = verified.salary_raw or salary_raw

            if verified.hard_requirements.degree is not None:
                eff_deg = verified.hard_requirements.degree.effective_value
                if eff_deg is not None:
                    degree_req = eff_deg
            if verified.hard_requirements.graduation_cohort is not None:
                eff_coh = verified.hard_requirements.graduation_cohort.effective_value
                if eff_coh is not None:
                    graduation_cohort = eff_coh

            ingest_skills = [
                IngestSkillItem(
                    raw_skill_name=sk.skill_name,
                    canonical_skill_name=sk.skill_name,
                    requirement_type=sk.requirement_type,
                    evidence_quote=sk.quote,
                    chunk_id=sk.source_chunk_id,
                    start_offset=sk.evidence.start_offset,
                    end_offset=sk.evidence.end_offset,
                    verification_status=sk.evidence.status,
                    verification_tier=sk.evidence.tier,
                )
                for sk in verified.skills
            ]
            verified_cnt = verified.verified_count
            needs_review_cnt = verified.needs_review_count
            unverified_cnt = verified.unverified_count
            extracted_payload_dict = verified.model_dump()
    elif use_rule_extractor:
        rule_res = extract_with_rules(
            title=clean_title,
            description_clean=clean_desc,
            chunks=chunks_dicts,
            company_name=company_name,
            degree_requirement=degree_req,
            salary_raw=salary_raw,
            raw_payload=raw.raw_payload,
        )
        company_name = rule_res.company_name or company_name
        category = rule_res.category
        recruitment_batch = rule_res.recruitment_batch
        degree_req = rule_res.degree_requirement or degree_req
        graduation_cohort = rule_res.graduation_cohort
        salary_min = rule_res.salary_min
        salary_max = rule_res.salary_max
        ingest_skills = [IngestSkillItem(**sk) for sk in rule_res.skills]
        extracted_payload_dict = rule_res.extracted_payload
        verified_cnt = rule_res.verified_count
        needs_review_cnt = rule_res.needs_review_count
        unverified_cnt = rule_res.unverified_count
        extraction_status = "extracted"

    # Multi-stage deduplication check
    skill_names_tuple = tuple(s.raw_skill_name for s in ingest_skills)
    dedup_decision = dedup.evaluate(
        DedupCandidate(
            job_id=f"{raw.source_platform}:{raw.external_job_id}",
            source_platform=raw.source_platform,
            external_job_id=raw.external_job_id,
            url_hash=url_hash,
            title=clean_title,
            company_name=company_name,
            city=city,
            graduation_cohort=graduation_cohort,
            recruitment_batch=recruitment_batch,
            skills=skill_names_tuple,
        ),
        existing_candidates,
    )

    # Data quality score Q
    quality = compute_quality_score(
        source_platform=raw.source_platform,
        title=clean_title,
        company_name=company_name,
        city=city,
        category=category,
        salary_raw=salary_raw,
        degree_requirement=degree_req,
        graduation_cohort=graduation_cohort,
        chunks=chunks_items,
        skills=ingest_skills,
        extraction_status=extraction_status,
        verified_count=verified_cnt,
        needs_review_count=needs_review_cnt,
        unverified_count=unverified_cnt,
        published_at=raw.published_at,
        now=now_utc or raw.crawled_at,
        is_structured_list=is_structured_list,
    )

    # 1024-d Dense Embedding (decoupled: API failure keeps job record intact)
    ingest_embeddings: list[IngestEmbeddingItem] = []
    if embedding_provider is not None:
        try:
            embed_input = f"{clean_title}\n{clean_desc}".strip()[:2000]
            vec = embedding_provider.embed_texts([embed_input])[0]
            ingest_embeddings.append(
                IngestEmbeddingItem(
                    embedding_type="full",
                    chunk_id="full",
                    chunk_text=embed_input,
                    embedding_model=getattr(embedding_provider, "model", embedding_model),
                    vector=vec,
                )
            )
        except Exception as exc:  # noqa: BLE001
            print(
                f"[WARN] embedding failed for {raw.source_platform}:{raw.external_job_id}: {type(exc).__name__}",
                file=sys.stderr,
            )

    record = IngestJobRecord(
        source_platform=raw.source_platform,
        source_channel=raw.source_channel,
        external_job_id=raw.external_job_id,
        url=raw.url,
        url_hash=url_hash,
        raw_title=raw.raw_title,
        raw_content=raw.raw_content,
        raw_payload=raw.raw_payload,
        content_hash=content_hash,
        published_at=raw.published_at,
        crawled_at=raw.crawled_at,
        title=clean_title,
        source_type=raw.source_type,
        extraction_status=extraction_status,
        company_name=company_name,
        city=city,
        category=category,
        employment_type=raw.employment_type,
        degree_requirement=degree_req,
        recruitment_batch=recruitment_batch,
        graduation_cohort=graduation_cohort,
        salary_raw=salary_raw,
        salary_min=salary_min,
        salary_max=salary_max,
        quality_score=quality.quality_score,
        description_clean=clean_desc,
        description_chunks=chunks_items,
        extracted_payload=extracted_payload_dict,
        skills=ingest_skills,
        embeddings=ingest_embeddings,
    )
    return record, dedup_decision


def convert_sample_to_ingest_record(
    sample: dict[str, Any],
    crawled_at_utc: datetime,
) -> IngestJobRecord:
    """Backward-compatible wrapper converting raw sample dict without LLM/Embedding calls."""
    raw = sample_dict_to_raw_payload(sample, crawled_at_utc=crawled_at_utc)
    rec, _ = process_raw_payload(raw)
    return rec


def load_raw_samples(source: str, input_file: str | None) -> list[RawJobPayload]:
    now_utc = datetime.now(timezone.utc)
    if input_file:
        path = Path(input_file)
        data = json.loads(path.read_text(encoding="utf-8"))
        items = list(data) if isinstance(data, list) else []
        return [sample_dict_to_raw_payload(it, crawled_at_utc=now_utc) for it in items]

    payloads: list[RawJobPayload] = []
    if source in ("swu", "all"):
        swu_path = RAW_SAMPLES_DIR / "swu_samples.json"
        if swu_path.exists():
            for it in json.loads(swu_path.read_text(encoding="utf-8")):
                payloads.append(sample_dict_to_raw_payload(it, crawled_at_utc=now_utc))
    if source in ("v2ex", "all"):
        v2ex_path = RAW_SAMPLES_DIR / "v2ex_samples.json"
        if v2ex_path.exists():
            for it in json.loads(v2ex_path.read_text(encoding="utf-8")):
                payloads.append(sample_dict_to_raw_payload(it, crawled_at_utc=now_utc))
    if source in ("ncss", "all"):
        ncss_path = RAW_SAMPLES_DIR / "ncss_internships_probe.json"
        if ncss_path.exists():
            raw_list = json.loads(ncss_path.read_text(encoding="utf-8"))
            wrapped = json.dumps({"flag": True, "data": {"list": raw_list}}, ensure_ascii=False)
            payloads.extend(
                SwuNcssInternshipsScraper().parse_response_text(
                    wrapped, crawled_at=now_utc
                )
            )
    return payloads


def _load_resume_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"sources": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("sources"), dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {"sources": {}}


def _save_resume_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_live_scrapers(source: str, limit_override: int | None) -> list[tuple[BaseScraper, int]]:
    pairs: list[tuple[BaseScraper, int]] = []
    if source in ("ncss_national", "all"):
        pairs.append((NcssNationalScraper(), limit_override if limit_override is not None else 800))
    if source in ("yunjiuye", "all"):
        for scr in build_university_scrapers(detail_delay_seconds=0.12, max_pages=4):
            per = limit_override if limit_override is not None else scr.school.default_limit
            pairs.append((scr, per))
    elif source == "swu":
        pairs.append((SwuCampusScraper(), limit_override if limit_override is not None else 20))
    if source in ("meituan", "all"):
        pairs.append((MeituanCampusScraper(), limit_override if limit_override is not None else 500))
    if source in ("iguopin", "all"):
        pairs.append((IguopinScraper(request_delay_seconds=2.6, max_pages=8), limit_override if limit_override is not None else 140))
    if source == "ncss":
        pairs.append((SwuNcssInternshipsScraper(), limit_override if limit_override is not None else 20))
    if source in ("v2ex", "all"):
        pairs.append((V2exJobsScraper(), limit_override if limit_override is not None else 20))
    return pairs


def _build_providers(
    provider_mode: str,
) -> tuple[StructuredLLMProvider | None, EmbeddingProvider | None, Any | None]:
    if provider_mode == "none":
        return None, None, None
    if provider_mode == "mock":
        llm_p: StructuredLLMProvider = MockLLMProvider()
        emb_p: EmbeddingProvider = MockEmbeddingProvider()
        graph = build_jd_extraction_graph(llm_p, max_retries=2)
        return llm_p, emb_p, graph

    settings = get_settings()
    if not settings.llm_api_key or not settings.embedding_api_key:
        raise RuntimeError(
            "LLM_API_KEY and EMBEDDING_API_KEY are required when --provider openai is selected."
        )
    llm_p = OpenAICompatibleLLMProvider(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        temperature=settings.llm_temperature,
    )
    emb_p = OpenAICompatibleEmbeddingProvider(
        api_key=settings.embedding_api_key,
        base_url=settings.embedding_base_url,
        model=settings.embedding_model,
        expected_dim=settings.embedding_dim,
    )
    graph = build_jd_extraction_graph(llm_p, max_retries=2)
    return llm_p, emb_p, graph


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="职镜 RoleLens External Stateless Worker Batch Runner"
    )
    parser.add_argument(
        "--source",
        choices=[
            "swu",
            "ncss",
            "ncss_national",
            "yunjiuye",
            "meituan",
            "iguopin",
            "v2ex",
            "all",
        ],
        default="all",
        help="Target source group.",
    )
    parser.add_argument(
        "--live-scrape",
        action="store_true",
        help="Fetch live records from external scrapers instead of reading local raw_samples.",
    )
    parser.add_argument(
        "--provider",
        choices=["none", "mock", "openai"],
        default="none",
        help="Extraction & embedding provider mode (default: none).",
    )
    parser.add_argument(
        "--extractor",
        choices=["auto", "rule", "llm", "none"],
        default="auto",
        help="Extraction strategy (auto uses rule for live-scrape without LLM provider).",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume using state-file (skips already fetched external_job_ids).",
    )
    parser.add_argument(
        "--state-file",
        default=str(DEFAULT_STATE_FILE),
        help="Path to worker checkpoint/resume JSON state file.",
    )
    parser.add_argument(
        "--input-file",
        default=None,
        help="Optional explicit path to a raw sample JSON array file.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional cap on number of records processed per source (or total for input-file).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50,
        help="Records per HTTP push batch (1..50, default 50).",
    )
    parser.add_argument(
        "--endpoint",
        default=None,
        help="Override target POST /internal/ingest/jobs URL.",
    )
    parser.add_argument(
        "--secret",
        default=None,
        help="Override INGEST_HMAC_SECRET.",
    )
    parser.add_argument(
        "--direct-db",
        action="store_true",
        help="Write processed batches directly to configured local PostgreSQL via IngestService.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Construct and self-verify signed batches locally without network calls.",
    )
    return parser


def _write_direct_to_db(
    records: list[IngestJobRecord],
    checkpoints: list[IngestCheckpointUpdate],
    *,
    batch_size: int = 50,
) -> dict[str, int]:
    import asyncio

    from backend.app.core.database import AsyncSessionLocal
    from backend.app.schemas.ingest import IngestJobsBatchRequest
    from backend.app.services.ingest_service import IngestService
    from backend.app.services.retriever import get_bm25_manager

    async def _run() -> dict[str, int]:
        totals = {"inserted": 0, "updated": 0, "unchanged": 0, "embeddings_upserted": 0}
        bm25 = get_bm25_manager()
        async with AsyncSessionLocal() as db:
            svc = IngestService(db_session=db, bm25_manager=bm25)
            # Group records by source_platform to pair checkpoints accurately
            cp_map = {cp.source_name: cp for cp in checkpoints}
            by_source: dict[str, list[IngestJobRecord]] = {}
            for r in records:
                by_source.setdefault(r.source_platform, []).append(r)

            for sname, s_records in by_source.items():
                cp = cp_map.pop(sname, None)
                for idx in range(0, len(s_records), batch_size):
                    chunk = s_records[idx : idx + batch_size]
                    is_last = idx + batch_size >= len(s_records)
                    resp = await svc.ingest_batch(
                        IngestJobsBatchRequest(jobs=chunk, checkpoint=cp if is_last else None)
                    )
                    totals["inserted"] += resp.inserted
                    totals["updated"] += resp.updated
                    totals["unchanged"] += resp.unchanged
                    totals["embeddings_upserted"] += resp.embeddings_upserted

            # Flush checkpoints for sources that returned 0 records (e.g. rate-limited / 304)
            for cp in cp_map.values():
                await svc.ingest_batch(IngestJobsBatchRequest(jobs=[], checkpoint=cp))
        return totals

    return asyncio.run(_run())


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    settings = get_settings()

    endpoint = args.endpoint or settings.ingest_api_url
    secret = args.secret or settings.ingest_hmac_secret
    if not secret and not args.direct_db:
        if args.dry_run:
            secret = "dry_run_ephemeral_hmac_secret"
        else:
            print(
                "Error: INGEST_HMAC_SECRET is required for live push (or pass --secret / --dry-run / --direct-db).",
                file=sys.stderr,
            )
            return 2

    _, emb_provider, extraction_graph = _build_providers(args.provider)
    if args.extractor == "rule":
        use_rule_extractor = True
        extraction_graph = None
    elif args.extractor == "none":
        use_rule_extractor = False
        extraction_graph = None
    elif args.extractor == "llm":
        use_rule_extractor = False
    else:
        use_rule_extractor = bool(args.live_scrape and args.provider == "none")

    state_path = Path(args.state_file)
    resume_state = _load_resume_state(state_path) if args.resume else {"sources": {}}

    raw_payloads: list[RawJobPayload] = []
    checkpoints: list[IngestCheckpointUpdate] = []
    source_stats: dict[str, dict[str, Any]] = {}

    if args.live_scrape:
        scraper_pairs = _build_live_scrapers(args.source, args.limit)
        for scr, per_limit in scraper_pairs:
            sname = scr.source_platform
            src_state = resume_state["sources"].setdefault(sname, {})
            known_ids = (
                set(src_state.get("seen_external_ids") or []) if args.resume else set()
            )
            try:
                res = scr.fetch(
                    limit=per_limit,
                    etag=src_state.get("etag"),
                    last_modified=src_state.get("last_modified"),
                    known_external_ids=known_ids,
                )
            except TypeError:
                # Backward-compat for custom test mocks without `known_external_ids`
                res = scr.fetch(
                    limit=per_limit,
                    etag=src_state.get("etag"),
                    last_modified=src_state.get("last_modified"),
                )
            except Exception as exc:  # noqa: BLE001
                err_msg = f"{type(exc).__name__}: {str(exc)[:160]}"
                source_stats[sname] = {
                    "status": "exception",
                    "error": err_msg,
                    "pages_requested": 0,
                    "raw_fetched": 0,
                    "parsed_ok": 0,
                    "skipped_known": 0,
                    "skipped_invalid": 0,
                    "quality_filtered": 0,
                    "deduplicated": 0,
                    "failed": 1,
                }
                print(f"[ERROR] source {sname} isolated failure: {err_msg}", file=sys.stderr)
                continue

            raw_payloads.extend(res.items)
            source_stats[sname] = {
                "status": res.status,
                "error": res.error_message,
                "pages_requested": res.pages_requested,
                "raw_fetched": res.raw_fetched or len(res.items),
                "parsed_ok": res.parsed_ok or len(res.items),
                "skipped_known": res.skipped_known,
                "skipped_invalid": res.skipped_invalid,
                "quality_filtered": 0,
                "deduplicated": 0,
                "failed": res.failed_count,
            }
            checkpoints.append(
                IngestCheckpointUpdate(
                    source_name=res.source_platform,
                    channel=res.source_channel,
                    endpoint_url=res.endpoint_url,
                    etag=res.etag,
                    last_modified=res.last_modified,
                    last_published_at=res.last_published_at,
                    last_status=res.status,
                )
            )
            if args.resume:
                merged_ids = sorted(
                    known_ids | {it.external_job_id for it in res.items}
                )[-5000:]
                src_state["seen_external_ids"] = merged_ids
                src_state["last_status"] = res.status
                src_state["etag"] = res.etag or src_state.get("etag")
                src_state["last_modified"] = res.last_modified or src_state.get("last_modified")
                src_state["updated_at"] = datetime.now(timezone.utc).isoformat()
                _save_resume_state(state_path, resume_state)
    else:
        raw_payloads = load_raw_samples(args.source, args.input_file)
        if args.limit is not None and args.limit >= 0:
            raw_payloads = raw_payloads[: args.limit]

    checkpoint: IngestCheckpointUpdate | None = checkpoints[0] if len(checkpoints) == 1 else None
    if checkpoint is None and not args.live_scrape and args.source in ("swu", "ncss", "v2ex") and raw_payloads:
        src_map = {
            "swu": ("swu_cqbys", "swu_campus", "https://swu.cqbys.com/campus"),
            "ncss": (
                "swu_ncss",
                "internships",
                "https://swu.ncss.cn/student/api/zeyuanhome/internships/",
            ),
            "v2ex": (
                "v2ex_jobs",
                "jobs_api",
                "https://www.v2ex.com/api/topics/show.json?node_name=jobs",
            ),
        }
        sname, schannel, surl = src_map[args.source]
        max_pub = max(
            (r.published_at for r in raw_payloads if r.published_at is not None),
            default=None,
        )
        checkpoint = IngestCheckpointUpdate(
            source_name=sname,
            channel=schannel,
            endpoint_url=surl,
            last_published_at=max_pub,
            last_status="worker_batch_ok",
        )
        checkpoints = [checkpoint]

    deduplicator = MultiStageDeduplicator()
    dedup_candidates: list[DedupCandidate] = []
    ingest_records: list[IngestJobRecord] = []
    skipped_no_text_count = 0
    quality_filtered_count = 0
    deduplicated_count = 0

    for raw_item in raw_payloads:
        rec, decision = process_raw_payload(
            raw_item,
            extraction_graph=extraction_graph,
            use_rule_extractor=use_rule_extractor,
            embedding_provider=emb_provider,
            embedding_model=getattr(emb_provider, "model", settings.embedding_model),
            deduplicator=deduplicator,
            existing_candidates=dedup_candidates,
        )
        sname = rec.source_platform
        st = source_stats.setdefault(
            sname,
            {
                "status": "ok",
                "error": None,
                "pages_requested": 0,
                "raw_fetched": 0,
                "parsed_ok": 0,
                "skipped_known": 0,
                "skipped_invalid": 0,
                "quality_filtered": 0,
                "deduplicated": 0,
                "failed": 0,
            },
        )
        if rec.extraction_status == "skipped_no_text":
            skipped_no_text_count += 1

        is_struct = bool((raw_item.raw_payload or {}).get("structured_list_record", False))
        q_ok, _ = is_quality_acceptable(
            title=rec.title,
            url=rec.url,
            company_name=rec.company_name,
            description_chunks=rec.description_chunks,
            extraction_status=rec.extraction_status,
            quality_score=float(rec.quality_score or 0.0),
            is_structured_list=is_struct,
        )
        if not q_ok:
            quality_filtered_count += 1
            st["quality_filtered"] += 1
            if args.live_scrape and rec.extraction_status == "skipped_no_text":
                # Do not insert pure poster-only empty announcements into live pool
                continue

        if decision.verdict == "duplicate":
            deduplicated_count += 1
            st["deduplicated"] += 1
            if args.live_scrape:
                continue

        ingest_records.append(rec)
        if decision.verdict == "new_job":
            dedup_candidates.append(
                DedupCandidate(
                    job_id=f"{rec.source_platform}:{rec.external_job_id}",
                    source_platform=rec.source_platform,
                    external_job_id=rec.external_job_id,
                    url_hash=rec.url_hash,
                    title=rec.title,
                    company_name=rec.company_name,
                    city=rec.city,
                    graduation_cohort=rec.graduation_cohort,
                    recruitment_batch=rec.recruitment_batch,
                    skills=tuple(s.raw_skill_name for s in rec.skills),
                )
            )

    if args.direct_db:
        db_totals = _write_direct_to_db(
            ingest_records,
            checkpoints,
            batch_size=min(args.batch_size, settings.ingest_max_batch_size),
        )
        direct_summary = {
            "mode": "direct_db",
            "provider": args.provider,
            "extractor": "rule" if use_rule_extractor else args.extractor,
            "total_records_submitted": len(ingest_records),
            "skipped_no_text_count": skipped_no_text_count,
            "quality_filtered_count": quality_filtered_count,
            "deduplicated_count": deduplicated_count,
            "db_totals": db_totals,
            "source_stats": source_stats,
        }
        print(json.dumps(direct_summary, ensure_ascii=False, indent=2))
        return 0

    client = IngestPushClient(
        endpoint_url=endpoint,
        hmac_secret=secret or "dry_run_ephemeral_hmac_secret",
        batch_size=min(args.batch_size, settings.ingest_max_batch_size),
    )

    if args.dry_run:
        prepared = client.prepare_batches(ingest_records, checkpoint=checkpoint)
        batch_summaries = []
        for b in prepared:
            expected_sig = compute_ingest_hmac_hex(
                secret or "dry_run_ephemeral_hmac_secret",
                b.headers["X-Ingest-Timestamp"],
                b.headers["X-Ingest-Nonce"],
                b.raw_body,
            )
            batch_summaries.append(
                {
                    "batch_index": b.batch_index,
                    "total_batches": b.total_batches,
                    "job_count": b.job_count,
                    "has_checkpoint": b.has_checkpoint,
                    "payload_bytes": len(b.raw_body),
                    "timestamp": b.headers["X-Ingest-Timestamp"],
                    "nonce_preview": b.headers["X-Ingest-Nonce"][:12] + "...",
                    "signature_preview": b.headers["X-Ingest-Signature"][:16] + "...",
                    "signature_self_verified": (
                        expected_sig == b.headers["X-Ingest-Signature"]
                    ),
                }
            )
        summary = {
            "mode": "dry_run",
            "provider": args.provider,
            "endpoint": endpoint,
            "total_records_prepared": len(ingest_records),
            "skipped_no_text_count": skipped_no_text_count,
            "quality_filtered_count": quality_filtered_count,
            "deduplicated_count": deduplicated_count,
            "total_batches": len(prepared),
            "quality_scores": [r.quality_score for r in ingest_records],
            "source_stats": source_stats,
            "batches": batch_summaries,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    responses = client.push_jobs(ingest_records, checkpoint=checkpoint)
    live_summary = {
        "mode": "live_push",
        "provider": args.provider,
        "endpoint": endpoint,
        "total_records_pushed": len(ingest_records),
        "skipped_no_text_count": skipped_no_text_count,
        "quality_filtered_count": quality_filtered_count,
        "deduplicated_count": deduplicated_count,
        "source_stats": source_stats,
        **client.summarize_responses(responses),
    }
    print(json.dumps(live_summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
