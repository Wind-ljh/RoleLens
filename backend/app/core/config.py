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

    app_name: str = "职镜 RoleLens API"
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
    llm_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        alias="LLM_BASE_URL",
    )
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_model: str = Field(default="qwen3.7-plus", alias="LLM_MODEL")
    llm_model_default: str = Field(default="", alias="LLM_MODEL_DEFAULT")
    llm_model_advanced: str = Field(default="qwen4-max", alias="LLM_MODEL_ADVANCED")
    llm_model_writing: str = Field(default="kimi-k3.1-pro", alias="LLM_MODEL_WRITING")
    llm_fallback_models: str = Field(
        default="qwen3.7-plus,qwen4-max,kimi-k3.1-pro",
        alias="LLM_FALLBACK_MODELS",
    )
    llm_temperature: float = Field(default=0.0, alias="LLM_TEMPERATURE")

    embedding_base_url: str = Field(
        default="https://api.siliconflow.cn/v1", alias="EMBEDDING_BASE_URL"
    )
    embedding_api_key: str = Field(default="", alias="EMBEDDING_API_KEY")
    embedding_model: str = Field(default="Qwen/Qwen3-Embedding-8B", alias="EMBEDDING_MODEL")
    embedding_dim: int = Field(default=1024, alias="EMBEDDING_DIM")

    # Cross-Encoder Reranker API (triggered ONLY on authenticated recommendation)
    reranker_base_url: str = Field(
        default="https://api.siliconflow.cn/v1", alias="RERANKER_BASE_URL"
    )
    reranker_api_key: str = Field(default="", alias="RERANKER_API_KEY")
    reranker_model: str = Field(
        default="Qwen/Qwen3-Reranker-8B", alias="RERANKER_MODEL"
    )
    reranker_timeout_seconds: float = Field(
        default=10.0, alias="RERANKER_TIMEOUT_SECONDS"
    )
    reranker_candidate_limit: int = Field(
        default=30, ge=1, le=100, alias="RERANKER_CANDIDATE_LIMIT"
    )

    # Commercialization Quota Light-Hooks
    initial_user_credits: int = Field(
        default=10, ge=0, alias="INITIAL_USER_CREDITS"
    )
    free_daily_llm_quota: int = Field(default=20, alias="FREE_DAILY_LLM_QUOTA")
    paid_daily_llm_quota: int = Field(default=200, alias="PAID_DAILY_LLM_QUOTA")
    free_daily_advanced_quota: int = Field(
        default=1, alias="FREE_DAILY_ADVANCED_QUOTA"
    )
    copilot_llm_timeout_seconds: float = Field(
        default=90.0, alias="COPILOT_LLM_TIMEOUT_SECONDS"
    )
    copilot_llm_connect_timeout_seconds: float = Field(
        default=10.0, alias="COPILOT_LLM_CONNECT_TIMEOUT_SECONDS"
    )
    copilot_llm_read_timeout_seconds: float = Field(
        default=90.0, alias="COPILOT_LLM_READ_TIMEOUT_SECONDS"
    )
    interview_question_reward_credits: int = Field(
        default=2, alias="INTERVIEW_QUESTION_REWARD_CREDITS"
    )
    interview_question_daily_reward_cap: int = Field(
        default=3, alias="INTERVIEW_QUESTION_DAILY_REWARD_CAP"
    )
    admin_api_secret: str = Field(default="", alias="ADMIN_API_SECRET")
    admin_emails: str = Field(default="", alias="ADMIN_EMAILS")

    # Lightweight JWT Authentication (Phase 5C) & Refresh Token / Cookie (Phase 5J)
    jwt_secret_key: str = Field(
        default="jobpilot-dev-jwt-secret-change-in-prod",
        alias="JWT_SECRET_KEY",
    )
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    jwt_expire_minutes: int = Field(
        default=60 * 24 * 7,
        alias="JWT_EXPIRE_MINUTES",
    )
    access_token_expire_minutes: int = Field(
        default=60,
        alias="ACCESS_TOKEN_EXPIRE_MINUTES",
    )
    refresh_token_remember_days: int = Field(
        default=30,
        alias="REFRESH_TOKEN_REMEMBER_DAYS",
    )
    refresh_token_session_days: int = Field(
        default=1,
        alias="REFRESH_TOKEN_SESSION_DAYS",
    )
    auth_cookie_secure: bool = Field(
        default=False,
        alias="AUTH_COOKIE_SECURE",
    )
    allow_demo_fallback: bool = Field(
        default=True,
        alias="ALLOW_DEMO_FALLBACK",
    )

    # Real SMTP Email Delivery (Phase 5J)
    smtp_host: str = Field(default="", alias="SMTP_HOST")
    smtp_port: int = Field(default=465, alias="SMTP_PORT")
    smtp_user: str = Field(default="", alias="SMTP_USER")
    smtp_password: str = Field(default="", alias="SMTP_PASSWORD")
    smtp_from: str = Field(default="", alias="SMTP_FROM")
    smtp_use_ssl: bool = Field(default=True, alias="SMTP_USE_SSL")
    smtp_timeout_seconds: float = Field(default=8.0, alias="SMTP_TIMEOUT_SECONDS")
    smtp_dev_mode: bool = Field(default=False, alias="SMTP_DEV_MODE")

    # Internal Signed Push Ingestion Settings (POST /internal/ingest/jobs)
    ingest_api_url: str = Field(
        default="http://127.0.0.1:8000/internal/ingest/jobs",
        alias="INGEST_API_URL",
    )
    ingest_hmac_secret: str = Field(default="", alias="INGEST_HMAC_SECRET")
    ingest_max_batch_size: int = Field(default=50, alias="INGEST_MAX_BATCH_SIZE")
    ingest_max_body_bytes: int = Field(
        default=5 * 1024 * 1024, alias="INGEST_MAX_BODY_BYTES"
    )
    ingest_timestamp_window_seconds: int = Field(
        default=300, alias="INGEST_TIMESTAMP_WINDOW_SECONDS"
    )
    ingest_nonce_cache_maxsize: int = Field(
        default=10000, alias="INGEST_NONCE_CACHE_MAXSIZE"
    )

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

    def get_admin_email_set(self) -> set[str]:
        """Parse comma-separated `ADMIN_EMAILS` into a lowercase, trimmed set."""
        return {
            item.strip().lower()
            for item in (self.admin_emails or "").split(",")
            if item.strip()
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
