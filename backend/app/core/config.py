"""Application configuration powered by Pydantic Settings v2."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Centralized, domain-agnostic configuration."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "JobPilot API"
    app_env: str = Field(default="development", alias="APP_ENV")
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Async PostgreSQL + pgvector connection string
    database_url: str = Field(
        default="postgresql+asyncpg://jobpilot:jobpilot_dev_pwd@localhost:5432/jobpilot",
        alias="DATABASE_URL",
    )

    # External OpenAI-Compatible Inference Endpoints
    llm_base_url: str = Field(default="https://api.siliconflow.cn/v1", alias="LLM_BASE_URL")
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_model: str = Field(default="Qwen/Qwen2.5-72B-Instruct", alias="LLM_MODEL")
    llm_temperature: float = Field(default=0.0, alias="LLM_TEMPERATURE")

    embedding_base_url: str = Field(
        default="https://api.siliconflow.cn/v1", alias="EMBEDDING_BASE_URL"
    )
    embedding_api_key: str = Field(default="", alias="EMBEDDING_API_KEY")
    embedding_model: str = Field(default="BAAI/bge-m3", alias="EMBEDDING_MODEL")
    embedding_dim: int = Field(default=1024, alias="EMBEDDING_DIM")

    # Externalized Domain Configurations
    skill_taxonomy_path: str = Field(
        default="config/skill_taxonomy.json", alias="SKILL_TAXONOMY_PATH"
    )
    extraction_prompt_path: str = Field(
        default="config/extraction_prompt.json", alias="EXTRACTION_PROMPT_PATH"
    )

    cors_origins: list[str] = Field(
        default=["http://localhost:5173", "http://127.0.0.1:5173"],
        alias="CORS_ORIGINS",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
