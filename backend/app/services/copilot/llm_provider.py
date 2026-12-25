"""Injectable OpenAI-compatible async LLM provider with static routing & fallback chain."""

from __future__ import annotations

import inspect
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Protocol

import httpx
from fastapi import Depends

from backend.app.core.config import Settings, get_settings
from backend.app.core.http_client import get_http_client
from backend.app.services.pii_sanitizer import sanitize_pii_text

logger = logging.getLogger("jobpilot.copilot.llm")

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_BEARER_TOKEN_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_SK_TOKEN_RE = re.compile(r"sk-[A-Za-z0-9._\-]{8,}", re.IGNORECASE)

_ADVANCED_ACTIONS = frozenset({"tailor_resume"})
_FAST_STRUCTURED_ACTIONS = frozenset({"interview_sprint"})
_WRITING_ACTIONS = frozenset({"cover_letter"})
_QUOTA_ERROR_HINTS = (
    "freetieronly",
    "allocationquota",
    "throttling",
    "rate_limit",
    "insufficient_quota",
    "quota",
    "用完即停",
    "额度",
)


class CopilotLLMError(RuntimeError):
    """Raised when the upstream LLM endpoint fails, returns bad status, or invalid JSON."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        model: str | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.model = model
        self.retryable = retryable


class CopilotLLMTimeoutError(CopilotLLMError):
    """Raised when the upstream LLM request exceeds timeout."""

    def __init__(
        self,
        message: str,
        *,
        model: str | None = None,
    ) -> None:
        super().__init__(message, status_code=504, model=model, retryable=True)


class CopilotLLMQuotaError(CopilotLLMError):
    """Raised on HTTP 429 or Bailian quota/free-tier exhaustion (retryable across chain)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = 429,
        model: str | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, model=model, retryable=True)


class CopilotLLMAuthError(CopilotLLMError):
    """Raised on missing key, HTTP 401, or non-quota HTTP 403 (fast-fail, NO fallback)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = 401,
        model: str | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, model=model, retryable=False)


class CopilotLLMProvider(Protocol):
    """Minimal injectable interface so pytest runs 100% offline with Mock providers."""

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        ...

    async def stream_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[str]:
        ...


def _dedupe_models(candidates: Sequence[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        name = (raw or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        ordered.append(name)
    return ordered


def resolve_model_chain(
    action_type: str,
    settings: Settings,
    *,
    mock_round: int | None = None,
) -> list[str]:
    """Deterministically map `action_type` (and mock round) to an ordered fallback model chain.

    Zero extra LLM intent classification latency:
    - High-reasoning / paid advanced (`tailor_resume`, `interview_sprint`, `mock_interview` round >= 3):
      advanced -> default -> writing -> global fallbacks
    - Chinese writing (`cover_letter`):
      writing -> default -> advanced -> global fallbacks
    - High-frequency balanced default (`search`, `job_diagnose`, `skill_gap`, `question_star`,
      `mock_interview` rounds 1-2, and general fallback):
      default -> writing -> advanced -> global fallbacks
    """
    default_m = (
        settings.llm_model_default or settings.llm_model or "qwen3.7-plus"
    ).strip()
    advanced_m = (settings.llm_model_advanced or "qwen4-max").strip()
    writing_m = (settings.llm_model_writing or "kimi-k3.1-pro").strip()
    global_fallbacks = [
        m.strip() for m in (settings.llm_fallback_models or "").split(",") if m.strip()
    ]

    if action_type in _ADVANCED_ACTIONS or (
        action_type == "mock_interview" and mock_round is not None and mock_round >= 3
    ):
        base = [advanced_m, default_m, writing_m]
    elif action_type in _FAST_STRUCTURED_ACTIONS:
        base = [default_m, advanced_m, writing_m]
    elif action_type in _WRITING_ACTIONS:
        base = [writing_m, default_m, advanced_m]
    else:
        base = [default_m, writing_m, advanced_m]

    return _dedupe_models([*base, *global_fallbacks])


def is_qwen_model(model: str) -> bool:
    """Return True strictly for Qwen family models where `enable_thinking` is supported."""
    return (model or "").strip().lower().startswith("qwen")


def build_chat_payload(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    stream: bool,
    json_mode: bool = False,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """Build OpenAI-compatible payload, disabling redundant thinking strictly on `qwen*`."""
    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "stream": stream,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if max_tokens is not None and max_tokens > 0:
        payload["max_tokens"] = max_tokens
    if is_qwen_model(model):
        payload["enable_thinking"] = False
    return payload


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    return None


def _extract_usage_metrics(obj: Any) -> dict[str, int]:
    """Defensively extract prompt/completion/cached token counts from OpenAI-compatible payloads."""
    if not isinstance(obj, dict):
        return {}
    usage = obj.get("usage")
    if not isinstance(usage, dict):
        return {}

    metrics: dict[str, int] = {}
    prompt_tokens = _safe_int(usage.get("prompt_tokens"))
    if prompt_tokens is not None:
        metrics["prompt_tokens"] = prompt_tokens

    completion_tokens = _safe_int(usage.get("completion_tokens"))
    if completion_tokens is not None:
        metrics["completion_tokens"] = completion_tokens

    cached_tokens: int | None = None
    prompt_details = usage.get("prompt_tokens_details")
    if isinstance(prompt_details, dict):
        cached_tokens = _safe_int(prompt_details.get("cached_tokens"))
    if cached_tokens is None:
        cached_tokens = _safe_int(usage.get("cached_tokens"))
    if cached_tokens is None:
        cached_tokens = _safe_int(usage.get("prompt_cache_hit_tokens"))
    if cached_tokens is not None:
        metrics["cached_tokens"] = cached_tokens
    return metrics


def _sanitize_error_detail(raw_text: str, api_key: str) -> str:
    """Scrub secrets, Bearer tokens, sk-* keys, and user PII before logging."""
    cleaned = (raw_text or "").replace("\r", " ").replace("\n", " ").strip()
    if api_key:
        cleaned = cleaned.replace(api_key, "[KEY_REDACTED]")
    cleaned = _BEARER_TOKEN_RE.sub("Bearer [REDACTED]", cleaned)
    cleaned = _SK_TOKEN_RE.sub("sk-[REDACTED]", cleaned)
    cleaned = sanitize_pii_text(cleaned)
    return cleaned[:240]


def _classify_http_error(
    *,
    status_code: int,
    body_text: str,
    model: str,
    api_key: str,
) -> CopilotLLMError:
    safe_reason = _sanitize_error_detail(body_text, api_key)
    low = (body_text or "").lower()

    if status_code == 401:
        return CopilotLLMAuthError(
            f"大模型鉴权失败（状态 401）：{safe_reason or 'API Key 无效或已失效'}，本次未扣除点数。",
            status_code=401,
            model=model,
        )

    if status_code == 403:
        if any(hint in low for hint in _QUOTA_ERROR_HINTS):
            return CopilotLLMQuotaError(
                f"模型额度已耗尽（状态 403）：{safe_reason or '免费额度已用完'}，本次未扣除点数。",
                status_code=403,
                model=model,
            )
        return CopilotLLMAuthError(
            f"大模型权限校验失败（状态 403）：{safe_reason or '无权访问目标模型或网关不匹配'}，本次未扣除点数。",
            status_code=403,
            model=model,
        )

    if status_code == 429 or any(hint in low for hint in _QUOTA_ERROR_HINTS):
        return CopilotLLMQuotaError(
            f"大模型触发限流或额度不足（状态 {status_code}）：{safe_reason or '请稍后重试'}，本次未扣除点数。",
            status_code=status_code,
            model=model,
        )

    return CopilotLLMError(
        f"AI 服务暂时不可用（状态 {status_code}），本次未扣除点数。",
        status_code=status_code,
        model=model,
        retryable=True,
    )


def _extract_json_object(raw_text: str, *, model: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise CopilotLLMError("上游模型返回了空内容。", model=model, retryable=True)
    fence_match = _JSON_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise CopilotLLMError(
                "上游模型未能返回合法的结构化结果。", model=model, retryable=True
            ) from None
        try:
            parsed = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise CopilotLLMError(
                "上游模型未能返回合法的结构化结果。", model=model, retryable=True
            ) from exc
    if not isinstance(parsed, dict):
        raise CopilotLLMError("上游模型返回结果格式异常。", model=model, retryable=True)
    return parsed


def action_timeout_seconds(settings: Settings) -> float:
    """One finite budget for the entire tool, not a fresh budget per fallback."""
    seconds = float(getattr(settings, "copilot_llm_timeout_seconds", 90.0))
    return seconds if math.isfinite(seconds) and seconds > 0 else 90.0


class OpenAICompatibleCopilotLLM:
    """OpenAI-compatible HTTP client supporting static routing & pre-first-token fallback."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.base_url = settings.llm_base_url.rstrip("/")
        self.api_key = settings.llm_api_key
        self.model = (
            settings.llm_model_default or settings.llm_model or "qwen3.7-plus"
        ).strip()
        self.temperature = settings.llm_temperature
        self.connect_timeout = float(
            getattr(settings, "copilot_llm_connect_timeout_seconds", 10.0)
        )
        budget = action_timeout_seconds(settings)
        read = float(getattr(settings, "copilot_llm_read_timeout_seconds", budget))
        self.read_timeout = min(budget, read) if read > 0 else budget
        self.default_timeout = self.read_timeout
        self._transport = transport

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._transport is None:
            yield get_http_client()  # The application owns this pool.
        else:
            async with httpx.AsyncClient(transport=self._transport) as client:
                yield client

    def _build_timeout(self, timeout_seconds: float | None = None) -> httpx.Timeout:
        read_t = (
            float(timeout_seconds)
            if timeout_seconds is not None and timeout_seconds > 0
            else self.read_timeout
        )
        return httpx.Timeout(
            connect=self.connect_timeout,
            read=read_t,
            write=30.0,
            pool=10.0,
        )

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise CopilotLLMAuthError(
                "尚未配置外部大模型密钥，请稍后再试。",
                status_code=401,
                model=self.model,
            )
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _resolve_models(self, model_chain: Sequence[str] | None) -> list[str]:
        if model_chain:
            deduped = _dedupe_models(model_chain)
            if deduped:
                return deduped
        return [self.model]

    async def _generate_json_once(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        timeout: httpx.Timeout,
        action_type: str,
        fallback_used: bool,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        payload = build_chat_payload(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=max(0.0, min(0.5, float(self.temperature))),
            stream=True,
            json_mode=True,
            max_tokens=max_tokens,
        )
        headers = self._headers()
        t0 = time.perf_counter()
        ttft_ms: int | None = None
        parts: list[str] = []
        usage_stats: dict[str, int] = {}

        try:
            async with self._client() as client:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                ) as resp:
                    if resp.status_code >= 400:
                        raw_err = (await resp.aread()).decode("utf-8", errors="ignore")
                        raise _classify_http_error(
                            status_code=resp.status_code,
                            body_text=raw_err,
                            model=model,
                            api_key=self.api_key,
                        )
                    content_type = (resp.headers.get("content-type") or "").lower()
                    if "text/event-stream" in content_type:
                        async for line in resp.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            raw = line[5:].strip()
                            if raw == "[DONE]":
                                break
                            try:
                                chunk = json.loads(raw)
                            except (TypeError, ValueError):
                                continue
                            usage_stats.update(_extract_usage_metrics(chunk))
                            try:
                                delta = (
                                    chunk["choices"][0]
                                    .get("delta", {})
                                    .get("content", "")
                                )
                            except (KeyError, IndexError, TypeError, ValueError):
                                continue
                            if delta:
                                if ttft_ms is None:
                                    ttft_ms = int((time.perf_counter() - t0) * 1000)
                                parts.append(str(delta))
                        content = "".join(parts)
                    else:
                        raw_body = (await resp.aread()).decode("utf-8", errors="ignore")
                        try:
                            data = json.loads(raw_body)
                            usage_stats.update(_extract_usage_metrics(data))
                            content = str(data["choices"][0]["message"]["content"])
                        except (KeyError, IndexError, TypeError, ValueError) as exc:
                            # Some proxies stream SSE without setting text/event-stream
                            if "data:" in raw_body:
                                for line in raw_body.splitlines():
                                    if not line.startswith("data:"):
                                        continue
                                    raw = line[5:].strip()
                                    if raw == "[DONE]":
                                        break
                                    try:
                                        chunk = json.loads(raw)
                                    except (TypeError, ValueError):
                                        continue
                                    usage_stats.update(_extract_usage_metrics(chunk))
                                    try:
                                        delta = (
                                            chunk["choices"][0]
                                            .get("delta", {})
                                            .get("content", "")
                                        )
                                    except (KeyError, IndexError, TypeError, ValueError):
                                        continue
                                    if delta:
                                        if ttft_ms is None:
                                            ttft_ms = int(
                                                (time.perf_counter() - t0) * 1000
                                            )
                                        parts.append(str(delta))
                                content = "".join(parts)
                            else:
                                raise CopilotLLMError(
                                    "AI 服务返回格式异常，本次未扣除点数。",
                                    model=model,
                                    retryable=True,
                                ) from exc
        except httpx.TimeoutException as exc:
            total_ms = int((time.perf_counter() - t0) * 1000)
            logger.warning(
                "Copilot JSON timeout: action_type=%s model=%s fallback_used=%s total_ms=%d",
                action_type,
                model,
                fallback_used,
                total_ms,
            )
            raise CopilotLLMTimeoutError(
                "AI 服务响应超时，本次未扣除点数。", model=model
            ) from exc
        except httpx.HTTPError as exc:
            safe_exc = _sanitize_error_detail(str(exc), self.api_key)
            raise CopilotLLMError(
                f"AI 服务连接异常（{safe_exc or '网络错误'}），本次未扣除点数。",
                model=model,
                retryable=True,
            ) from exc

        total_ms = int((time.perf_counter() - t0) * 1000)
        if ttft_ms is None:
            ttft_ms = total_ms
        logger.info(
            "Copilot JSON complete: action_type=%s model=%s fallback_used=%s ttft_ms=%d total_ms=%d prompt_tokens=%s completion_tokens=%s cached_tokens=%s",
            action_type,
            model,
            fallback_used,
            ttft_ms,
            total_ms,
            usage_stats.get("prompt_tokens"),
            usage_stats.get("completion_tokens"),
            usage_stats.get("cached_tokens"),
        )
        return _extract_json_object(str(content), model=model)

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
        model_chain: Sequence[str] | None = None,
        action_type: str | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        timeout = self._build_timeout(timeout_seconds)
        models = self._resolve_models(model_chain)
        act = action_type or "unknown"
        last_exc: CopilotLLMError | None = None

        for idx, model in enumerate(models):
            try:
                return await self._generate_json_once(
                    model=model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    timeout=timeout,
                    action_type=act,
                    fallback_used=(idx > 0),
                    max_tokens=max_tokens,
                )
            except CopilotLLMAuthError as exc:
                logger.error(
                    "Copilot JSON auth fast-fail: action_type=%s model=%s status=%s error_type=%s reason=%s",
                    act,
                    model,
                    exc.status_code,
                    type(exc).__name__,
                    _sanitize_error_detail(str(exc), self.api_key),
                )
                raise
            except CopilotLLMError as exc:
                last_exc = exc
                if idx + 1 < len(models):
                    logger.warning(
                        "Copilot JSON fallback: action_type=%s failed_model=%s next_model=%s status=%s error_type=%s reason=%s",
                        act,
                        model,
                        models[idx + 1],
                        exc.status_code,
                        type(exc).__name__,
                        _sanitize_error_detail(str(exc), self.api_key),
                    )
                    continue
                logger.error(
                    "Copilot JSON chain exhausted: action_type=%s last_model=%s status=%s error_type=%s reason=%s",
                    act,
                    model,
                    exc.status_code,
                    type(exc).__name__,
                    _sanitize_error_detail(str(exc), self.api_key),
                )
                raise

        assert last_exc is not None
        raise last_exc

    async def stream_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
        model_chain: Sequence[str] | None = None,
        action_type: str | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]:
        timeout = self._build_timeout(timeout_seconds)
        models = self._resolve_models(model_chain)
        act = action_type or "unknown"
        last_exc: CopilotLLMError | None = None

        for idx, model in enumerate(models):
            emitted_any = False
            t0 = time.perf_counter()
            ttft_ms: int | None = None
            usage_stats: dict[str, int] = {}
            payload = build_chat_payload(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=max(0.1, min(0.7, float(self.temperature or 0.3))),
                stream=True,
                json_mode=False,
                max_tokens=max_tokens,
            )
            try:
                headers = self._headers()
                async with self._client() as client:
                    async with client.stream(
                        "POST",
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                        timeout=timeout,
                    ) as resp:
                        if resp.status_code >= 400:
                            raw_err = (await resp.aread()).decode("utf-8", errors="ignore")
                            raise _classify_http_error(
                                status_code=resp.status_code,
                                body_text=raw_err,
                                model=model,
                                api_key=self.api_key,
                            )
                        async for line in resp.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            raw = line[5:].strip()
                            if raw == "[DONE]":
                                break
                            try:
                                chunk = json.loads(raw)
                            except (TypeError, ValueError):
                                continue
                            usage_stats.update(_extract_usage_metrics(chunk))
                            try:
                                delta = (
                                    chunk["choices"][0]
                                    .get("delta", {})
                                    .get("content", "")
                                )
                            except (KeyError, IndexError, TypeError, ValueError):
                                continue
                            if delta:
                                if ttft_ms is None:
                                    ttft_ms = int((time.perf_counter() - t0) * 1000)
                                emitted_any = True
                                yield str(delta)
                total_ms = int((time.perf_counter() - t0) * 1000)
                logger.info(
                    "Copilot stream complete: action_type=%s model=%s fallback_used=%s ttft_ms=%d total_ms=%d prompt_tokens=%s completion_tokens=%s cached_tokens=%s",
                    act,
                    model,
                    (idx > 0),
                    ttft_ms if ttft_ms is not None else total_ms,
                    total_ms,
                    usage_stats.get("prompt_tokens"),
                    usage_stats.get("completion_tokens"),
                    usage_stats.get("cached_tokens"),
                )
                return
            except CopilotLLMAuthError as exc:
                logger.error(
                    "Copilot stream auth fast-fail: action_type=%s model=%s status=%s error_type=%s reason=%s",
                    act,
                    model,
                    exc.status_code,
                    type(exc).__name__,
                    _sanitize_error_detail(str(exc), self.api_key),
                )
                raise
            except httpx.TimeoutException as exc:
                err = CopilotLLMTimeoutError(
                    "AI 服务响应超时，本次未扣除点数。", model=model
                )
                last_exc = err
                if emitted_any or idx + 1 >= len(models):
                    logger.warning(
                        "Copilot stream timeout: action_type=%s model=%s emitted_any=%s status=504",
                        act,
                        model,
                        emitted_any,
                    )
                    raise err from exc
                logger.warning(
                    "Copilot stream fallback: action_type=%s failed_model=%s next_model=%s status=504 error_type=TimeoutException reason=upstream timeout",
                    act,
                    model,
                    models[idx + 1],
                )
            except httpx.HTTPError as exc:
                safe_exc = _sanitize_error_detail(str(exc), self.api_key)
                err = CopilotLLMError(
                    f"AI 服务连接异常（{safe_exc or '网络错误'}），本次未扣除点数。",
                    model=model,
                    retryable=True,
                )
                last_exc = err
                if emitted_any or idx + 1 >= len(models):
                    logger.warning(
                        "Copilot stream network error: action_type=%s model=%s emitted_any=%s reason=%s",
                        act,
                        model,
                        emitted_any,
                        safe_exc,
                    )
                    raise err from exc
                logger.warning(
                    "Copilot stream fallback: action_type=%s failed_model=%s next_model=%s status=%s error_type=%s reason=%s",
                    act,
                    model,
                    models[idx + 1],
                    err.status_code,
                    type(exc).__name__,
                    safe_exc,
                )
            except CopilotLLMError as exc:
                last_exc = exc
                if emitted_any or idx + 1 >= len(models):
                    logger.warning(
                        "Copilot stream error: action_type=%s model=%s emitted_any=%s status=%s error_type=%s reason=%s",
                        act,
                        model,
                        emitted_any,
                        exc.status_code,
                        type(exc).__name__,
                        _sanitize_error_detail(str(exc), self.api_key),
                    )
                    raise
                logger.warning(
                    "Copilot stream fallback: action_type=%s failed_model=%s next_model=%s status=%s error_type=%s reason=%s",
                    act,
                    model,
                    models[idx + 1],
                    exc.status_code,
                    type(exc).__name__,
                    _sanitize_error_detail(str(exc), self.api_key),
                )

        if last_exc is not None:
            raise last_exc


def _supports_kwarg(fn: Any, kwarg: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    if kwarg in sig.parameters:
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


async def invoke_json_routed(
    llm: CopilotLLMProvider,
    *,
    system_prompt: str,
    user_prompt: str,
    model_chain: Sequence[str],
    action_type: str,
    timeout_seconds: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """Invoke `llm.generate_json` passing routing chain when supported by the provider."""
    kwargs: dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "timeout_seconds": timeout_seconds,
    }
    if _supports_kwarg(llm.generate_json, "model_chain"):
        kwargs["model_chain"] = model_chain
    if _supports_kwarg(llm.generate_json, "action_type"):
        kwargs["action_type"] = action_type
    if max_tokens is not None and _supports_kwarg(llm.generate_json, "max_tokens"):
        kwargs["max_tokens"] = max_tokens
    return await llm.generate_json(**kwargs)


async def invoke_stream_routed(
    llm: CopilotLLMProvider,
    *,
    system_prompt: str,
    user_prompt: str,
    model_chain: Sequence[str],
    action_type: str,
    timeout_seconds: float | None = None,
    max_tokens: int | None = None,
) -> AsyncIterator[str]:
    """Invoke `llm.stream_text` passing routing chain when supported by the provider."""
    kwargs: dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "timeout_seconds": timeout_seconds,
    }
    if _supports_kwarg(llm.stream_text, "model_chain"):
        kwargs["model_chain"] = model_chain
    if _supports_kwarg(llm.stream_text, "action_type"):
        kwargs["action_type"] = action_type
    if max_tokens is not None and _supports_kwarg(llm.stream_text, "max_tokens"):
        kwargs["max_tokens"] = max_tokens
    async for delta in llm.stream_text(**kwargs):
        yield delta


def get_copilot_llm_provider(
    settings: Settings = Depends(get_settings),
) -> CopilotLLMProvider:
    """FastAPI dependency returning the configured OpenAI-compatible Copilot LLM client."""
    return OpenAICompatibleCopilotLLM(settings)
