#!/usr/bin/env python3
"""Idempotent seed script importing real Stage 1 samples into PostgreSQL.

Rules enforced:
- Strictly preserves NULL for unextracted fields (company_name, city, category, salary_raw).
- Links jobs <-> job_sources via job_source_links (M:N, 1:1 initial seed).
- Upserts source_checkpoints (V2EX ETag & SWU published_at watermark) and skills taxonomy.
- Safe to run repeatedly without creating duplicate rows.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.core.database import AsyncSessionLocal, engine  # noqa: E402
from backend.app.models import (  # noqa: E402
    Job,
    JobSource,
    JobSourceLink,
    JobVersion,
    Skill,
    SourceCheckpoint,
)
from worker.pipelines.chunker import build_description_chunks, chunks_to_dicts  # noqa: E402
from worker.pipelines.cleaner import clean_plain_text  # noqa: E402

RAW_SAMPLES_DIR = REPO_ROOT / "data" / "raw_samples"
SKILL_TAXONOMY_FILE = REPO_ROOT / "config" / "skill_taxonomy.json"
CHINA_TZ = timezone(timedelta(hours=8))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_swu_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip().replace("发布", "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=CHINA_TZ)
        except ValueError:
            continue
    return None


def parse_iso_or_epoch(iso_val: str | None, epoch_val: Any) -> datetime | None:
    if iso_val:
        try:
            return datetime.fromisoformat(iso_val)
        except ValueError:
            pass
    if isinstance(epoch_val, (int, float)):
        return datetime.fromtimestamp(epoch_val, tz=timezone.utc)
    return None


async def seed_skills() -> tuple[int, int]:
    inserted = 0
    skipped = 0
    if not SKILL_TAXONOMY_FILE.exists():
        return inserted, skipped

    taxonomy = json.loads(SKILL_TAXONOMY_FILE.read_text(encoding="utf-8"))
    async with AsyncSessionLocal() as session:
        for item in taxonomy.get("skills", []):
            canonical = item["canonical"]
            existing = (
                await session.execute(
                    select(Skill).where(Skill.canonical_name == canonical)
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    Skill(
                        canonical_name=canonical,
                        domain=item.get("domain"),
                        aliases=item.get("aliases", []),
                        protect_in_tokenizer=bool(item.get("protect_in_tokenizer", True)),
                    )
                )
                inserted += 1
            else:
                existing.domain = item.get("domain")
                existing.aliases = item.get("aliases", [])
                existing.protect_in_tokenizer = bool(
                    item.get("protect_in_tokenizer", True)
                )
                skipped += 1
        await session.commit()
    return inserted, skipped


async def upsert_sample_record(
    *,
    source_platform: str,
    source_channel: str,
    source_type: str,
    external_job_id: str,
    url: str,
    url_hash: str,
    raw_title: str,
    raw_content: str,
    content_hash: str,
    published_at: datetime | None,
    raw_payload: dict[str, Any],
    company_name: str | None = None,
    city: str | None = None,
    salary_raw: str | None = None,
) -> str:
    """Idempotently insert or update a single raw sample + initial 1:1 Job link."""
    clean_title = " ".join(raw_title.split())
    clean_desc = clean_plain_text(raw_content)
    desc_chunks = chunks_to_dicts(build_description_chunks(clean_desc))

    async with AsyncSessionLocal() as session:
        stmt = select(JobSource).where(
            JobSource.source_platform == source_platform,
            JobSource.external_job_id == external_job_id,
        )
        existing_source = (await session.execute(stmt)).scalar_one_or_none()

        if existing_source is None:
            new_source = JobSource(
                source_platform=source_platform,
                source_channel=source_channel,
                external_job_id=external_job_id,
                url=url,
                url_hash=url_hash,
                raw_title=raw_title,
                raw_content=raw_content,
                raw_payload=raw_payload,
                content_hash=content_hash,
                published_at=published_at,
            )
            session.add(new_source)
            await session.flush()

            session.add(
                JobVersion(
                    source_id=new_source.id,
                    version_no=1,
                    content_hash=content_hash,
                    raw_title=raw_title,
                    raw_content=raw_content,
                )
            )

            new_job = Job(
                title=clean_title,
                company_name=company_name,
                city=city,
                category=None,
                source_type=source_type,
                extraction_status="pending",
                salary_raw=salary_raw,
                description_clean=clean_desc,
                description_chunks=desc_chunks,
                published_at=published_at,
            )
            session.add(new_job)
            await session.flush()

            session.add(
                JobSourceLink(
                    job_id=new_job.id,
                    source_id=new_source.id,
                    is_primary=True,
                )
            )
            await session.commit()
            return "inserted"

        # Existing source found: check content_hash for version evolution
        link_exists = (
            await session.execute(
                select(JobSourceLink).where(JobSourceLink.source_id == existing_source.id)
            )
        ).scalars().first()

        if existing_source.content_hash != content_hash:
            max_ver = (
                await session.execute(
                    select(func.coalesce(func.max(JobVersion.version_no), 0)).where(
                        JobVersion.source_id == existing_source.id
                    )
                )
            ).scalar_one()

            existing_source.raw_title = raw_title
            existing_source.raw_content = raw_content
            existing_source.raw_payload = raw_payload
            existing_source.content_hash = content_hash
            existing_source.published_at = published_at

            session.add(
                JobVersion(
                    source_id=existing_source.id,
                    version_no=int(max_ver) + 1,
                    content_hash=content_hash,
                    raw_title=raw_title,
                    raw_content=raw_content,
                )
            )
            if link_exists is not None:
                linked_job = await session.get(Job, link_exists.job_id)
                if linked_job is not None:
                    linked_job.title = clean_title
                    linked_job.description_clean = clean_desc
                    linked_job.description_chunks = desc_chunks
                    linked_job.extraction_status = "pending"
            await session.commit()
            return "updated"

        # Ensure link exists even if interrupted previously
        if link_exists is None:
            new_job = Job(
                title=clean_title,
                company_name=company_name,
                city=city,
                category=None,
                source_type=source_type,
                extraction_status="pending",
                salary_raw=salary_raw,
                description_clean=clean_desc,
                description_chunks=desc_chunks,
                published_at=published_at,
            )
            session.add(new_job)
            await session.flush()
            session.add(
                JobSourceLink(
                    job_id=new_job.id,
                    source_id=existing_source.id,
                    is_primary=True,
                )
            )
            await session.commit()
            return "relinked"

        # Backfill description_chunks & description_clean if previously seeded before Stage 3
        linked_job = await session.get(Job, link_exists.job_id)
        if linked_job is not None and (
            linked_job.description_chunks is None or linked_job.description_clean != clean_desc
        ):
            linked_job.description_clean = clean_desc
            linked_job.description_chunks = desc_chunks
            await session.commit()
            return "backfilled"

        return "skipped"


async def upsert_checkpoints(
    max_swu_pub: datetime | None,
    max_v2ex_pub: datetime | None,
) -> None:
    report_path = RAW_SAMPLES_DIR / "smoke_test_report.json"
    v2ex_etag: str | None = None
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        v2ex_etag = (
            ((report.get("sources") or {}).get("v2ex") or {}).get("http") or {}
        ).get("etag")

    now_utc = datetime.now(timezone.utc)
    checkpoints = [
        {
            "source_name": "swu_cqbys",
            "channel": "swu_campus",
            "endpoint_url": "https://swu.cqbys.com/campus",
            "etag": None,
            "last_modified": None,
            "last_published_at": max_swu_pub,
            "last_run_at": now_utc,
            "last_status": "seeded_ok",
        },
        {
            "source_name": "v2ex_jobs",
            "channel": "jobs_api",
            "endpoint_url": "https://www.v2ex.com/api/topics/show.json?node_name=jobs",
            "etag": v2ex_etag,
            "last_modified": None,
            "last_published_at": max_v2ex_pub,
            "last_run_at": now_utc,
            "last_status": "seeded_ok",
        },
    ]

    async with AsyncSessionLocal() as session:
        for cp in checkpoints:
            existing = (
                await session.execute(
                    select(SourceCheckpoint).where(
                        SourceCheckpoint.source_name == cp["source_name"],
                        SourceCheckpoint.channel == cp["channel"],
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(SourceCheckpoint(**cp))
            else:
                existing.endpoint_url = cp["endpoint_url"]
                existing.etag = cp["etag"]
                existing.last_published_at = cp["last_published_at"]
                existing.last_run_at = cp["last_run_at"]
                existing.last_status = cp["last_status"]
        await session.commit()


async def run_seed() -> None:
    swu_file = RAW_SAMPLES_DIR / "swu_samples.json"
    v2ex_file = RAW_SAMPLES_DIR / "v2ex_samples.json"
    if not swu_file.exists() or not v2ex_file.exists():
        raise FileNotFoundError(
            "Raw sample files missing under data/raw_samples/. Run smoke_test_sources.py first."
        )

    swu_samples: list[dict[str, Any]] = json.loads(swu_file.read_text(encoding="utf-8"))
    v2ex_samples: list[dict[str, Any]] = json.loads(v2ex_file.read_text(encoding="utf-8"))

    skills_ins, skills_skip = await seed_skills()

    stats = {"inserted": 0, "updated": 0, "backfilled": 0, "skipped": 0, "relinked": 0}
    max_swu_pub: datetime | None = None
    max_v2ex_pub: datetime | None = None

    # 1. Seed SWU campus announcements (strictly preserve NULL for unextracted fields)
    for item in swu_samples:
        pub_dt = parse_swu_datetime(item.get("published_at_raw"))
        if pub_dt and (max_swu_pub is None or pub_dt > max_swu_pub):
            max_swu_pub = pub_dt

        content = item.get("content") or ""
        url = item["url"]
        outcome = await upsert_sample_record(
            source_platform=item.get("source_name", "swu_cqbys"),
            source_channel=item.get("channel", "swu_campus"),
            source_type="campus_announcement",
            external_job_id=str(item["external_job_id"]),
            url=url,
            url_hash=item.get("url_hash") or sha256_text(url),
            raw_title=item["title"],
            raw_content=content,
            content_hash=item.get("content_hash") or sha256_text(content),
            published_at=pub_dt,
            raw_payload=item,
            company_name=item.get("company"),  # None in raw sample -> stays NULL
            city=item.get("location_raw"),     # None in raw sample -> stays NULL
            salary_raw=item.get("salary_raw"), # None in raw sample -> stays NULL
        )
        stats[outcome] += 1

    # 2. Seed V2EX jobs API posts (strictly preserve NULL for unextracted fields)
    for item in v2ex_samples:
        pub_dt = parse_iso_or_epoch(item.get("created_iso"), item.get("created"))
        if pub_dt and (max_v2ex_pub is None or pub_dt > max_v2ex_pub):
            max_v2ex_pub = pub_dt

        content = item.get("content") or ""
        url = item["url"]
        node_name = (item.get("node") or {}).get("name") or "jobs_api"
        outcome = await upsert_sample_record(
            source_platform=item.get("source_name", "v2ex_jobs"),
            source_channel=node_name,
            source_type="single_job",
            external_job_id=str(item["external_job_id"]),
            url=url,
            url_hash=item.get("url_hash") or sha256_text(url),
            raw_title=item["title"],
            raw_content=content,
            content_hash=item.get("content_hash") or sha256_text(content),
            published_at=pub_dt,
            raw_payload=item,
            company_name=None,
            city=None,
            salary_raw=None,
        )
        stats[outcome] += 1

    await upsert_checkpoints(max_swu_pub=max_swu_pub, max_v2ex_pub=max_v2ex_pub)

    async with AsyncSessionLocal() as session:
        total_jobs = (await session.execute(select(func.count(Job.id)))).scalar_one()
        total_sources = (
            await session.execute(select(func.count(JobSource.id)))
        ).scalar_one()
        total_links = (
            await session.execute(select(func.count()).select_from(JobSourceLink))
        ).scalar_one()
        total_versions = (
            await session.execute(select(func.count(JobVersion.id)))
        ).scalar_one()
        total_checkpoints = (
            await session.execute(select(func.count(SourceCheckpoint.id)))
        ).scalar_one()

    await engine.dispose()

    print("=== Seed Summary ===")
    print(f"Skills taxonomy : inserted={skills_ins}, unchanged={skills_skip}")
    print(
        f"Sample records  : inserted={stats['inserted']}, updated={stats['updated']}, "
        f"backfilled={stats['backfilled']}, skipped={stats['skipped']}, "
        f"relinked={stats['relinked']}"
    )
    print(
        f"DB Totals       : jobs={total_jobs}, job_sources={total_sources}, "
        f"job_source_links={total_links}, job_versions={total_versions}, "
        f"source_checkpoints={total_checkpoints}"
    )


if __name__ == "__main__":
    asyncio.run(run_seed())
