"""OpenAI-compatible external API client wrapper for LLM and BAAI/bge-m3 Embeddings."""

from __future__ import annotations

from openai import AsyncOpenAI

from backend.app.core.config import get_settings


def get_llm_client() -> AsyncOpenAI:
    settings = get_settings()
    return AsyncOpenAI(
        api_key=settings.llm_api_key or "EMPTY_KEY",
        base_url=settings.llm_base_url,
    )


def get_embedding_client() -> AsyncOpenAI:
    settings = get_settings()
    return AsyncOpenAI(
        api_key=settings.embedding_api_key or settings.llm_api_key or "EMPTY_KEY",
        base_url=settings.embedding_base_url,
    )
