"""Application settings, loaded from environment variables (and `.env` in development)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Nodus AI"
    environment: Literal["development", "test", "staging", "production"] = "development"
    debug: bool = False
    api_prefix: str = "/api/v1"

    database_url: str = "postgresql+psycopg://nodus:nodus@localhost:5432/nodus"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    redis_url: str = "redis://localhost:6379/0"  # empty => in-process rate limiting (single instance only)
    # Serverless (e.g. Vercel sets VERCEL=1): no connection pool kept between invocations.
    serverless: bool = Field(default=False, validation_alias=AliasChoices("SERVERLESS", "VERCEL"))
    # Shared secret for the scheduled-job endpoints (/api/v1/cron/*). Empty => those endpoints are disabled.
    cron_secret: str = ""

    # Security. JWT secret MUST be provided outside development; see validate_secret.
    jwt_secret: str = Field(default="dev-only-change-me-dev-only-change-me", min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    password_reset_minutes: int = 30
    cors_origins: list[str] = ["http://localhost:5173"]
    login_rate_limit_per_minute: int = 10

    # Localisation defaults (per-organisation overrides live in organisation settings).
    default_timezone: str = "Asia/Kolkata"
    default_currency: str = "INR"

    # Business rule defaults.
    expiry_alert_days: list[int] = [30, 60, 90, 180]
    adjustment_approval_threshold_inr: float = 5000.0

    # Integrations. Empty value => simulated/console adapter (documented in docs/06-integrations.md).
    # Assistant LLM. "auto": OpenRouter if its key is set, else Anthropic if its key is set, else rule-based.
    llm_provider: Literal["auto", "openrouter", "anthropic", "rule_based"] = "auto"
    anthropic_api_key: str = ""
    llm_model: str = "claude-opus-5-5"
    openrouter_api_key: str = ""
    # Free models (":free") cost nothing but are rate-limited by OpenRouter (see docs/06-integrations.md).
    openrouter_model: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    # Tried in order if the primary fails. Keep them ":free" to stay free: OpenRouter bills the model that answers.
    openrouter_fallback_models: list[str] = ["nvidia/nemotron-3.5-super-vl:free", "openrouter/free"]
    email_provider: Literal["console", "smtp"] = "console"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = "no-reply@nodus.local"
    frontend_url: str = "http://localhost:5173"

    @field_validator("database_url")
    @classmethod
    def normalise_database_url(cls, value: str) -> str:
        # Hosted Postgres providers (Neon, Supabase, ...) hand out postgres:// or postgresql:// URLs; use psycopg 3.
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix) :]
        return value

    @field_validator("jwt_secret")
    @classmethod
    def validate_secret(cls, value: str, info) -> str:  # noqa: ANN001
        env = info.data.get("environment", "development")
        if env in ("staging", "production") and value.startswith("dev-only"):
            raise ValueError("JWT_SECRET must be set to a strong secret outside development")
        return value

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    return Settings()
