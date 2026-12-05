#!/usr/bin/env python3
"""Optional live LLM extraction smoke test on 2 real Stage 1 samples.

Requires LLM_API_KEY configured in `.env`. Never invoked by offline pytest.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.core.config import get_settings  # noqa: E402
from worker.extractors.jd_extractor import (  # noqa: E402
    OpenAICompatibleLLMProvider,
    build_jd_extraction_graph,
)
from worker.pipelines.chunker import build_description_chunks, chunks_to_dicts  # noqa: E402


def main() -> int:
    settings = get_settings()
    if not settings.llm_api_key or settings.llm_api_key == "your_api_key_here":
        print(
            "LLM_API_KEY is not configured in .env. "
            "Skipping live API smoke test (offline pytest covers all extraction logic)."
        )
        return 0

    provider = OpenAICompatibleLLMProvider(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        temperature=settings.llm_temperature,
    )
    graph = build_jd_extraction_graph(provider)

    swu_samples = json.loads(
        (REPO_ROOT / "data" / "raw_samples" / "swu_samples.json").read_text(encoding="utf-8")
    )
    v2ex_samples = json.loads(
        (REPO_ROOT / "data" / "raw_samples" / "v2ex_samples.json").read_text(encoding="utf-8")
    )
    targets = [swu_samples[0], v2ex_samples[0]]

    for sample in targets:
        chunks = chunks_to_dicts(build_description_chunks(sample["content"]))
        out = graph.invoke({"chunks": chunks})
        print(f"\n=== {sample['source_name']} | {sample['title']} ===")
        print("status:", out.get("extraction_status"))
        print("trace :", out.get("trace_log"))
        if out.get("verified_result") is not None:
            print(out["verified_result"].model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
