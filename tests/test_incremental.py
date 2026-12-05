"""Tests for 3-state incremental change detector (new / unchanged / content_updated)."""

from __future__ import annotations

from worker.pipelines.incremental import (
    ExistingSourceSnapshot,
    IncomingSourceRecord,
    IncrementalChangeDetector,
    compute_content_hash,
    compute_url_hash,
)


def test_incremental_detector_three_states() -> None:
    url = "https://swu.cqbys.com/campus/view/id/741218"
    original_content = "中核霞浦核电有限公司2027年校园招聘公告\n面向2027届毕业生。"

    detector = IncrementalChangeDetector(
        [
            ExistingSourceSnapshot(
                source_platform="swu_cqbys",
                external_job_id="741218",
                url_hash=compute_url_hash(url),
                content_hash=compute_content_hash(original_content),
                current_version=1,
            )
        ]
    )

    # 1. new
    dec_new = detector.detect(
        IncomingSourceRecord(
            source_platform="swu_cqbys",
            external_job_id="741999",
            url="https://swu.cqbys.com/campus/view/id/741999",
            raw_content="全新校招公告正文",
        )
    )
    assert dec_new.status == "new"
    assert dec_new.should_reclean is True
    assert dec_new.should_create_version is True
    assert dec_new.next_version_no == 1

    # 2. unchanged (even with CRLF normalization difference)
    dec_same = detector.detect(
        IncomingSourceRecord(
            source_platform="swu_cqbys",
            external_job_id="741218",
            url=url,
            raw_content="中核霞浦核电有限公司2027年校园招聘公告\r\n面向2027届毕业生。  ",
        )
    )
    assert dec_same.status == "unchanged"
    assert dec_same.should_reclean is False
    assert dec_same.should_create_version is False
    assert dec_same.next_version_no == 1

    # 3. content_updated
    dec_updated = detector.detect(
        IncomingSourceRecord(
            source_platform="swu_cqbys",
            external_job_id="741218",
            url=url,
            raw_content="中核霞浦核电有限公司2027年校园招聘公告\n新增算法研发岗位，截止时间延期。",
        )
    )
    assert dec_updated.status == "content_updated"
    assert dec_updated.should_reclean is True
    assert dec_updated.should_create_version is True
    assert dec_updated.next_version_no == 2
    assert dec_updated.previous_content_hash == compute_content_hash(original_content)


def test_incremental_detector_url_hash_fallback() -> None:
    url = "https://www.v2ex.com/t/1262280#reply1"
    content = "招聘 AI Infra 工程师"
    detector = IncrementalChangeDetector(
        [
            ExistingSourceSnapshot(
                source_platform="v2ex_jobs",
                external_job_id="1262280",
                url_hash=compute_url_hash("https://www.v2ex.com/t/1262280/"),
                content_hash=compute_content_hash(content),
                current_version=2,
            )
        ]
    )

    decision = detector.detect(
        IncomingSourceRecord(
            source_platform="v2ex_jobs",
            external_job_id=None,
            url=url,
            raw_content=content,
        )
    )
    assert decision.status == "unchanged"
    assert decision.external_job_id == "1262280"
    assert decision.next_version_no == 2
