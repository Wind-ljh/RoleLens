"""LangGraph state machine for domain-agnostic JD structured extraction.

Architecture & Security Guarantees:
- LangGraph is used strictly for the structured extraction state machine.
- Prompts and skill taxonomies are externalized (`config/extraction_prompt.json`
  and `config/skill_taxonomy.json`), keeping code 100% major/domain-agnostic.
- Raw JD chunks are isolated inside `<untrusted_jd_content>...</untrusted_jd_content>`
  with closing-tag escaping to neutralize prompt injection.
- External LLM calls go through an injectable `StructuredLLMProvider` protocol so
  pytest runs 100% offline with zero API cost.
- Evidence verification runs as a deterministic final Python node (`EvidenceVerifier`).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from openai import OpenAI
from pydantic import ValidationError

from backend.app.schemas.extraction import (
    LLMJDExtractionOutput,
    VerifiedJDExtractionResult,
)
from worker.pipelines.evidence_verifier import EvidenceVerifier

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TAXONOMY_PATH = REPO_ROOT / "config" / "skill_taxonomy.json"
DEFAULT_PROMPT_PATH = REPO_ROOT / "config" / "extraction_prompt.json"


@dataclass(frozen=True, slots=True)
class LLMCallResult:
    raw_text: str
    model_name: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None


class StructuredLLMProvider(Protocol):
    """Injectable external LLM provider interface (OpenAI-compatible or Fake)."""

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult: ...


class OpenAICompatibleLLMProvider:
    """Calls external OpenAI-compatible Chat Completions API (no local heavy models)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.0,
        timeout: float = 60.0,
    ) -> None:
        self.model = model
        self.temperature = temperature
        self._client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        t0 = time.perf_counter()
        schema_hint = json.dumps(json_schema, ensure_ascii=False)
        resp = self._client.chat.completions.create(
            model=self.model,
            temperature=self.temperature,
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "system",
                    "content": f"{system_prompt}\n\n输出 JSON Schema 约束:\n{schema_hint}",
                },
                {"role": "user", "content": user_prompt},
            ],
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        content = resp.choices[0].message.content or "{}"
        usage = resp.usage
        return LLMCallResult(
            raw_text=content,
            model_name=self.model,
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            latency_ms=elapsed_ms,
        )


def _escape_untrusted_delimiters(text: str) -> str:
    """Prevent prompt-injection tag breakout inside `<untrusted_jd_content>`."""
    return re.sub(
        r"</?\s*untrusted_jd_content\s*>",
        "[escaped_tag]",
        text,
        flags=re.IGNORECASE,
    )


def _strip_markdown_fences(raw_text: str) -> str:
    stripped = raw_text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


class ExtractionState(TypedDict, total=False):
    chunks: list[dict[str, str]]
    prompt_version: str
    system_prompt: str
    user_prompt: str
    attempts: int
    max_retries: int
    raw_llm_text: str
    llm_output: LLMJDExtractionOutput | None
    verified_result: VerifiedJDExtractionResult | None
    extraction_status: Literal["pending", "extracted", "failed"]
    error_message: str | None
    trace_log: dict[str, Any]


def load_external_configs(
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
    prompt_path: Path = DEFAULT_PROMPT_PATH,
) -> tuple[dict[str, Any], dict[str, Any]]:
    taxonomy = json.loads(taxonomy_path.read_text(encoding="utf-8"))
    prompt_cfg = json.loads(prompt_path.read_text(encoding="utf-8"))
    return taxonomy, prompt_cfg


def build_jd_extraction_graph(
    llm_provider: StructuredLLMProvider,
    *,
    verifier: EvidenceVerifier | None = None,
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
    prompt_path: Path = DEFAULT_PROMPT_PATH,
    max_retries: int = 1,
):
    """Compile the LangGraph JD structured extraction & deterministic verification workflow."""
    evidence_verifier = verifier or EvidenceVerifier()
    taxonomy, prompt_cfg = load_external_configs(taxonomy_path, prompt_path)
    json_schema = LLMJDExtractionOutput.model_json_schema()

    categories_compact = [
        {"code": c["code"], "label": c["label"]} for c in taxonomy.get("categories", [])
    ]
    skills_compact = [
        {"canonical": s["canonical"], "aliases": s.get("aliases", [])}
        for s in taxonomy.get("skills", [])
    ]

    def prepare_prompt_node(state: ExtractionState) -> ExtractionState:
        chunks = state["chunks"]
        formatted_lines = [
            f"[{c['chunk_id']}] {_escape_untrusted_delimiters(c['text'])}"
            for c in chunks
        ]
        user_prompt = prompt_cfg["user_prompt_template"].format(
            categories_json=json.dumps(categories_compact, ensure_ascii=False),
            skills_json=json.dumps(skills_compact, ensure_ascii=False),
            formatted_chunks="\n".join(formatted_lines),
        )
        return {
            "prompt_version": prompt_cfg.get("prompt_version", "unknown"),
            "system_prompt": prompt_cfg["system_prompt"],
            "user_prompt": user_prompt,
            "attempts": 0,
            "max_retries": max_retries,
            "extraction_status": "pending",
            "error_message": None,
        }

    def call_llm_node(state: ExtractionState) -> ExtractionState:
        attempts = state.get("attempts", 0) + 1
        user_prompt = state["user_prompt"]
        prev_error = state.get("error_message")
        if prev_error:
            user_prompt = (
                f"{user_prompt}\n\n"
                f"上次输出的 JSON 校验失败，请修正格式与字段约束后重新输出纯 JSON。\n"
                f"校验错误摘要: {prev_error[:400]}"
            )

        try:
            call_res = llm_provider.complete_json(
                system_prompt=state["system_prompt"],
                user_prompt=user_prompt,
                json_schema=json_schema,
            )
            cleaned_json = _strip_markdown_fences(call_res.raw_text)
            parsed = LLMJDExtractionOutput.model_validate_json(cleaned_json)
            return {
                "attempts": attempts,
                "raw_llm_text": call_res.raw_text,
                "llm_output": parsed,
                "error_message": None,
                "trace_log": {
                    "trace_type": "jd_extraction",
                    "model_name": call_res.model_name,
                    "prompt_version": state.get("prompt_version"),
                    "prompt_tokens": call_res.prompt_tokens,
                    "completion_tokens": call_res.completion_tokens,
                    "latency_ms": call_res.latency_ms,
                    "attempts": attempts,
                    "status": "success",
                },
            }
        except (ValidationError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
            return {
                "attempts": attempts,
                "llm_output": None,
                "error_message": f"{type(exc).__name__}: {exc}",
                "trace_log": {
                    "trace_type": "jd_extraction",
                    "model_name": getattr(llm_provider, "model", "unknown"),
                    "prompt_version": state.get("prompt_version"),
                    "attempts": attempts,
                    "status": "error",
                    "error_message": str(exc)[:500],
                },
            }

    def route_after_llm(state: ExtractionState) -> str:
        if state.get("llm_output") is not None:
            return "verify_evidence"
        if state.get("attempts", 0) <= state.get("max_retries", max_retries):
            return "call_llm"
        return "mark_failed"

    def verify_evidence_node(state: ExtractionState) -> ExtractionState:
        llm_out = state["llm_output"]
        assert llm_out is not None
        verified = evidence_verifier.verify_extraction(state["chunks"], llm_out)
        trace = dict(state.get("trace_log") or {})
        trace["metadata_json"] = {
            "verified_count": verified.verified_count,
            "needs_review_count": verified.needs_review_count,
            "unverified_count": verified.unverified_count,
        }
        return {
            "verified_result": verified,
            "extraction_status": "extracted",
            "trace_log": trace,
        }

    def mark_failed_node(state: ExtractionState) -> ExtractionState:
        return {
            "verified_result": None,
            "extraction_status": "failed",
        }

    graph = StateGraph(ExtractionState)
    graph.add_node("prepare_prompt", prepare_prompt_node)
    graph.add_node("call_llm", call_llm_node)
    graph.add_node("verify_evidence", verify_evidence_node)
    graph.add_node("mark_failed", mark_failed_node)

    graph.add_edge(START, "prepare_prompt")
    graph.add_edge("prepare_prompt", "call_llm")
    graph.add_conditional_edges(
        "call_llm",
        route_after_llm,
        {
            "verify_evidence": "verify_evidence",
            "call_llm": "call_llm",
            "mark_failed": "mark_failed",
        },
    )
    graph.add_edge("verify_evidence", END)
    graph.add_edge("mark_failed", END)

    return graph.compile()
