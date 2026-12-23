"""Offline regression checks for job, company and waterline read paths."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import event

from backend.app.api import meta
from backend.app.models.job import SourceCheckpoint
from tests.test_phase4c_patch import _seed_job_with_source, patch_env as patch_env


def _capture_selects(engine) -> list[str]:
    queries = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT"):
            queries.append(statement.lower())

    return queries


def test_filtered_pages_and_company_read_only_required_columns(patch_env):
    client = patch_env["client"]
    now = datetime.now(timezone.utc)
    latest = now - timedelta(days=1)
    older = now - timedelta(days=10)
    with patch_env["SessionLocal"]() as session:
        first = _seed_job_with_source(
            session, title="Python A", category="ai_algorithm", job_pub=older,
            source_pubs=[("a", older), ("a", older), ("b", latest)],
        )
        second = _seed_job_with_source(
            session, title="Python B", category="tech_rd", job_pub=latest,
            source_pubs=[("a", None)],
        )
        first.created_at, second.created_at = latest, older
        for title, platform in [("Java", "a"), ("Python C", "b")]:
            _seed_job_with_source(
                session, title=title, category="tech_rd", job_pub=now,
                source_pubs=[(platform, now)],
            )
        session.commit()
        queries = _capture_selects(session.get_bind())

    params = dict(
        source_platform="a", source_type="single_job", keyword=" python ",
        category="tech_rd", published_within_days=3, page_size=1,
    )
    for page, job in enumerate((first, second), start=1):
        queries.clear()
        data = client.get("/api/jobs", params={**params, "page": page}).json()
        assert data["total"] == 2 and len(data["items"]) == 1
        item = data["items"][0]
        assert item["id"] == str(job.id)
        assert datetime.fromisoformat(item["published_at"].replace("Z", "+00:00")) == latest
        assert item["primary_source_url"].endswith(f"/a/{job.id}/0")
        assert item["source_platforms"] == (["a", "b"] if page == 1 else ["a"])
        assert len(queries) == 3  # count, page, links with sources
        assert "distinct" not in queries[0]
        assert not any(col in " ".join(queries) for col in (
            "description_clean", "description_chunks", "extracted_payload", "raw_content", "raw_payload",
        ))

    queries.clear()
    detail = client.get("/api/companies/detail", params={"name": first.company_name}).json()
    assert detail["active_job_count"] == 4
    sql = " ".join(queries)
    assert "description_chunks" in sql
    assert not any(col in sql for col in ("description_clean", "extracted_payload", "raw_content", "raw_payload", ".url"))


def test_waterline_reloads_changed_config_and_live_rows(patch_env, tmp_path, monkeypatch):
    client = patch_env["client"]
    labels = tmp_path / "labels.json"
    taxonomy = tmp_path / "taxonomy.json"
    monkeypatch.setattr(meta, "SOURCE_WEIGHTS_PATH", labels)
    monkeypatch.setattr(meta, "SKILL_TAXONOMY_PATH", taxonomy)
    labels.write_text('{"source_labels":{"a":"Alpha"}}', encoding="utf-8")
    taxonomy.write_text('{"categories":[{"code":"new","aliases":["old"]}]}', encoding="utf-8")
    reads = []
    read_text = Path.read_text

    def track_read(path, *args, **kwargs):
        if path in (labels, taxonomy):
            reads.append(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", track_read)
    with patch_env["SessionLocal"]() as session:
        _seed_job_with_source(
            session, title="A", category=" OLD ", job_pub=None,
            source_pubs=[("a", None), ("a", None), ("b", None)],
        )
        for channel in ("one", "two"):
            session.add(SourceCheckpoint(source_name="a", channel=channel, endpoint_url=""))
        session.commit()
        queries = _capture_selects(session.get_bind())

    first = client.get("/api/meta/waterline").json()
    assert len(queries) == 3 and "job_skills" not in " ".join(queries)
    assert first["total_active_jobs"] == 1
    assert [(s["display_name"], s["channel"], s["active_job_count"]) for s in first["sources"]] == [
        ("Alpha", "one", 1), ("Alpha", "two", 1), ("b", "default", 1),
    ]
    with patch_env["SessionLocal"]() as session:
        _seed_job_with_source(session, title="B", category=" ", job_pub=None, source_pubs=[])
        session.commit()
    second = client.get("/api/meta/waterline").json()
    assert second["total_active_jobs"] == 2
    assert {c["code"]: c["active_job_count"] for c in second["categories"]} == {"new": 1, "uncategorized": 1}
    assert reads.count(labels) == reads.count(taxonomy) == 1

    labels.write_text('{"source_labels":{"a":"Updated"}}', encoding="utf-8")
    taxonomy.write_text('{"categories":[{"code":"changed","aliases":["old"]}]}', encoding="utf-8")
    third = client.get("/api/meta/waterline").json()
    assert third["sources"][0]["display_name"] == "Updated"
    assert third["categories"][0] == {"code": "changed", "label": "changed", "active_job_count": 1}

    labels.unlink()
    taxonomy.write_text("{", encoding="utf-8")
    fallback = client.get("/api/meta/waterline").json()
    assert fallback["sources"][0]["display_name"] == "a"
    assert {c["code"] for c in fallback["categories"]} == {"OLD", "uncategorized"}
