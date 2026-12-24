"""LangGraph state machine for domain-agnostic JD structured extraction.

Architecture & Security Guarantees:
- LangGraph is used strictly for the structured extraction state machine.
- Prompts and skill taxonomies are externalized (`config/extraction_prompt.json`
  and `config/skill_taxonomy.json`), keeping code 100% major/domain-agnostic.
- Raw JD chunks are isolated inside `<untrusted_jd_content>...</untrusted_jd_content>`
  with closing-tag escaping to neutralize prompt injection.
- Bounded classified self-correction (default `max_retries = 2`):
  - Error Type A (`schema_error`): Pydantic/JSON format violation feedback.
  - Error Type B (`evidence_miss`): exact field name, failed quote, and target
    `chunk_id` feedback instructing verbatim citation or `null`/`unknown`.
  - After exhausting retries, unverified hard requirements safely degrade to
    `gate_status="unknown"`, `gate_value="unknown"`, `effective_value=None` without
    ever relaxing deterministic Tier 1/2 verification rules.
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
        schema_hint = json.dumps(json_schema, ensure_ascii=False, sort_keys=True)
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
    retry_count: int
    max_retries: int
    error_type: Literal["schema_error", "evidence_miss"] | None
    feedback_message: str | None
    retry_history: list[dict[str, Any]]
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


def _collect_unverified_items(
    verified: VerifiedJDExtractionResult,
) -> list[dict[str, str]]:
    misses: list[dict[str, str]] = []
    for sk in verified.skills:
        if sk.evidence.status != "verified":
            misses.append(
                {
                    "field": f"skills[{sk.skill_name}]",
                    "chunk_id": sk.source_chunk_id,
                    "quote": sk.quote,
                    "status": sk.evidence.status,
                }
            )

    hr = verified.hard_requirements
    for field_name, req in (
        ("hard_requirements.degree", hr.degree),
        ("hard_requirements.graduation_cohort", hr.graduation_cohort),
        ("hard_requirements.min_internship_months", hr.min_internship_months),
    ):
        if req is not None and req.evidence.status != "verified":
            misses.append(
                {
                    "field": field_name,
                    "chunk_id": req.source_chunk_id,
                    "quote": req.quote,
                    "status": req.evidence.status,
                }
            )
    return misses


def _apply_safe_degradation(
    verified: VerifiedJDExtractionResult,
    retry_history: list[dict[str, Any]],
) -> VerifiedJDExtractionResult:
    """Safely degrade unverified skills/hard requirements to `unknown` after retries exhaust."""
    degraded_hr: list[str] = []
    hr = verified.hard_requirements

    for short_name, req in (
        ("degree", hr.degree),
        ("graduation_cohort", hr.graduation_cohort),
        ("min_internship_months", hr.min_internship_months),
    ):
        if req is not None and req.evidence.status != "verified":
            req.effective_value = None
            req.gate_status = "unknown"
            req.gate_value = "unknown"
            degraded_hr.append(short_name)

    for sk in verified.skills:
        if sk.evidence.status != "verified":
            sk.requirement_type = "unknown"

    verified.degraded_hard_requirements = degraded_hr
    verified.retry_history = list(retry_history)
    return verified


def build_jd_extraction_graph(
    llm_provider: StructuredLLMProvider,
    *,
    verifier: EvidenceVerifier | None = None,
    taxonomy_path: Path = DEFAULT_TAXONOMY_PATH,
    prompt_path: Path = DEFAULT_PROMPT_PATH,
    max_retries: int = 2,
):
    """Compile the LangGraph JD structured extraction & bounded self-correction workflow."""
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
    categories_json = json.dumps(categories_compact, ensure_ascii=False, sort_keys=True)
    skills_json = json.dumps(skills_compact, ensure_ascii=False, sort_keys=True)
    user_prompt_template = prompt_cfg["user_prompt_template"]
    taxonomy_in_user = (
        "{categories_json}" in user_prompt_template
        or "{skills_json}" in user_prompt_template
    )
    compiled_system_prompt = (
        prompt_cfg["system_prompt"]
        if taxonomy_in_user
        else (
            f"{prompt_cfg['system_prompt']}\n\n"
            f"参考全专业岗位类别词表（请选择最贴近的 category code；若均不适用可填 general_management 或 null）：\n"
            f"{categories_json}\n\n"
            f"参考全专业标准技能与证书词典（原文出现其他专业技能、工具或证书也可据实抽取）：\n"
            f"{skills_json}"
        )
    )

    def prepare_prompt_node(state: ExtractionState) -> ExtractionState:
        chunks = state["chunks"]
        formatted_lines = [
            f"[{c['chunk_id']}] {_escape_untrusted_delimiters(c['text'])}"
            for c in chunks
        ]
        format_kwargs: dict[str, str] = {"formatted_chunks": "\n".join(formatted_lines)}
        if taxonomy_in_user:
            format_kwargs["categories_json"] = categories_json
            format_kwargs["skills_json"] = skills_json
        user_prompt = user_prompt_template.format(**format_kwargs)
        return {
            "prompt_version": prompt_cfg.get("prompt_version", "unknown"),
            "system_prompt": compiled_system_prompt,
            "user_prompt": user_prompt,
            "attempts": 0,
            "retry_count": 0,
            "max_retries": max_retries,
            "error_type": None,
            "feedback_message": None,
            "retry_history": [],
            "extraction_status": "pending",
            "error_message": None,
        }

    def call_llm_node(state: ExtractionState) -> ExtractionState:
        attempts = state.get("attempts", 0) + 1
        retry_count = max(0, attempts - 1)
        user_prompt = state["user_prompt"]
        feedback = state.get("feedback_message")
        err_type = state.get("error_type")

        if feedback:
            if err_type == "schema_error":
                user_prompt = (
                    f"{user_prompt}\n\n"
                    f"[自修正反馈 - 类型A: Schema/JSON格式错误]\n"
                    f"上次输出未能通过 JSON Schema 校验，请修正字段名、类型或结构后重新输出纯 JSON。\n"
                    f"{feedback}"
                )
            elif err_type == "evidence_miss":
                user_prompt = (
                    f"{user_prompt}\n\n"
                    f"[自修正反馈 - 类型B: 原文证据未命中]\n"
                    f"以下字段的引用 quote 未能在对应分块原文中通过精确匹配，请严格逐字摘录对应分块原文；"
                    f"若原文无明确依据，请将该字段置为 null 或将要求级别置为 unknown。\n"
                    f"{feedback}"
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
                "retry_count": retry_count,
                "raw_llm_text": call_res.raw_text,
                "llm_output": parsed,
                "error_type": None,
                "error_message": None,
                "trace_log": {
                    "trace_type": "jd_extraction",
                    "model_name": call_res.model_name,
                    "prompt_version": state.get("prompt_version"),
                    "prompt_tokens": call_res.prompt_tokens,
                    "completion_tokens": call_res.completion_tokens,
                    "latency_ms": call_res.latency_ms,
                    "attempts": attempts,
                    "retry_count": retry_count,
                    "status": "success",
                },
            }
        except (ValidationError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
            summary = f"{type(exc).__name__}: {str(exc)[:400]}"
            history = list(state.get("retry_history") or [])
            history.append(
                {
                    "attempt": attempts,
                    "error_type": "schema_error",
                    "detail": summary,
                }
            )
            return {
                "attempts": attempts,
                "retry_count": retry_count,
                "llm_output": None,
                "error_type": "schema_error",
                "feedback_message": f"校验错误摘要: {summary}",
                "error_message": summary,
                "retry_history": history,
                "trace_log": {
                    "trace_type": "jd_extraction",
                    "model_name": getattr(llm_provider, "model", "unknown"),
                    "prompt_version": state.get("prompt_version"),
                    "attempts": attempts,
                    "retry_count": retry_count,
                    "status": "error",
                    "error_message": summary,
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
        misses = _collect_unverified_items(verified)
        attempts = state.get("attempts", 1)
        limit_retries = state.get("max_retries", max_retries)
        history = list(state.get("retry_history") or [])

        if misses and attempts <= limit_retries:
            miss_lines = [
                f"- 字段 `{m['field']}` (目标分块 `{m['chunk_id']}`, 失败引文: \"{m['quote']}\", 判定: {m['status']})"
                for m in misses
            ]
            feedback_msg = "\n".join(miss_lines)
            history.append(
                {
                    "attempt": attempts,
                    "error_type": "evidence_miss",
                    "missed_fields": [m["field"] for m in misses],
                }
            )
            return {
                "verified_result": verified,
                "error_type": "evidence_miss",
                "feedback_message": feedback_msg,
                "retry_history": history,
                "extraction_status": "pending",
            }

        final_verified = _apply_safe_degradation(verified, history)
        trace = dict(state.get("trace_log") or {})
        trace["metadata_json"] = {
            "verified_count": final_verified.verified_count,
            "needs_review_count": final_verified.needs_review_count,
            "unverified_count": final_verified.unverified_count,
            "degraded_hard_requirements": final_verified.degraded_hard_requirements,
            "retry_history": history,
        }
        return {
            "verified_result": final_verified,
            "error_type": None,
            "feedback_message": None,
            "retry_history": history,
            "extraction_status": "extracted",
            "trace_log": trace,
        }

    def route_after_verify(state: ExtractionState) -> str:
        if state.get("extraction_status") == "extracted":
            return "end"
        return "call_llm"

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
    graph.add_conditional_edges(
        "verify_evidence",
        route_after_verify,
        {
            "call_llm": "call_llm",
            "end": END,
        },
    )
    graph.add_edge("mark_failed", END)

    return graph.compile()
