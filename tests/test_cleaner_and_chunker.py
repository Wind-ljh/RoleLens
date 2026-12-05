"""Tests for block-aware HTML cleaner and immutable deterministic chunker."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from worker.pipelines.chunker import build_description_chunks, chunks_to_dicts
from worker.pipelines.cleaner import clean_html_to_text, clean_plain_text


def test_inline_tags_do_not_break_lines() -> None:
    html = (
        "<div>"
        "<h1><font>中核霞浦核电有限公司</font><span>202</span><span>7</span>年校园招聘公告</h1>"
        "<p>岗位要求：熟悉 <strong>Python</strong>、<b>FastAPI</b> 与 "
        "<a href='https://example.com'><em>PostgreSQL</em></a>，<u>沟通良好</u>。</p>"
        "<ul><li>具备良好的数据结构基础</li><li>有 LLM 项目经验优先</li></ul>"
        "<p>第一行<br/>第二行</p>"
        "</div>"
    )
    cleaned = clean_html_to_text(html)
    lines = cleaned.splitlines()

    assert "中核霞浦核电有限公司2027年校园招聘公告" in lines[0]
    assert "202\n7" not in cleaned
    assert "熟悉 Python、FastAPI 与 PostgreSQL，沟通良好。" in cleaned
    assert "具备良好的数据结构基础" in lines
    assert "有 LLM 项目经验优先" in lines
    assert "第一行" in lines and "第二行" in lines


def test_clean_plain_text_normalizes_crlf_and_excess_blank_lines() -> None:
    raw = "一、岗位职责\r\n\r\n\r\n\r\n1. 负责后端研发\u200b   \r\n2. 熟悉\xa0Python\r\n"
    cleaned = clean_plain_text(raw)
    assert "\r" not in cleaned
    assert "\u200b" not in cleaned
    assert "\n\n\n" not in cleaned
    assert cleaned == "一、岗位职责\n\n1. 负责后端研发\n2. 熟悉 Python"


def test_real_swu_snapshot_inline_span_regression() -> None:
    snap_path = Path("data/raw_samples/swu_campus_detail_sample.html")
    if not snap_path.exists():
        pytest.skip("Optional real SWU HTML snapshot not present in workspace")

    from scripts.smoke_test_sources import decode_cqbys_inline_sections

    html = snap_path.read_text(encoding="utf-8")
    _, _, fragments = decode_cqbys_inline_sections(html)
    cleaned = clean_html_to_text("\n".join(fragments))
    assert "中核霞浦核电有限公司2027年校园招聘公告" in cleaned
    assert "202\n7" not in cleaned


def test_chunker_stability_and_immutability() -> None:
    text = (
        "一、岗位介绍\n"
        "负责 AI 推荐系统核心后端研发。\n\n"
        "二、任职要求\n"
        "1. 本科及以上学历，2027届毕业生。\n"
        "2. 精通 Python 与 PostgreSQL。"
    )
    chunks_run1 = build_description_chunks(text)
    chunks_run2 = build_description_chunks(text)

    assert chunks_run1 == chunks_run2
    dicts = chunks_to_dicts(chunks_run1)
    assert [d["chunk_id"] for d in dicts] == ["c1", "c2", "c3", "c4", "c5"]
    assert dicts[3]["text"] == "1. 本科及以上学历，2027届毕业生。"

    with pytest.raises(FrozenInstanceError):
        chunks_run1[0].text = "mutated"  # type: ignore[misc]
