"""Central application configuration.

All configuration comes from environment variables and an optional ``.env`` file
(project root). Credentials are never hardcoded; see ``.env.example`` for the
variable names.

Owner: shared infrastructure (maintained by project lead).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent

# Providers supported by the LLM provider adapter (agents/llm_provider.py).
SUPPORTED_LLM_PROVIDERS = ("gemini", "openai", "openai-compatible", "ollama")


class Settings(BaseSettings):
    """AgentSwarm settings loaded from environment variables / ``.env``."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM provider ------------------------------------------------------
    llm_provider: str = Field(default="gemini", description="gemini | openai | openai-compatible | ollama")
    llm_model: str = Field(default="gemini-2.5-flash", description="Model identifier for the provider")
    llm_api_key: str | None = Field(default=None, description="Provider API key (empty for ollama)")
    llm_base_url: str | None = Field(
        default=None,
        description="Endpoint override for openai-compatible providers or a local Ollama server",
    )

    # --- Bounded autonomy limits -------------------------------------------
    agent_timeout_seconds: float = Field(default=60.0, gt=0)
    agent_max_attempts: int = Field(default=3, ge=1, le=10)

    # --- Risk detection thresholds (deterministic rules; Phase 5) -----------
    risk_repeated_denial_threshold: int = Field(default=3, ge=1, le=100)
    risk_rate_limit_max_requests: int = Field(default=10, ge=1, le=10000)
    risk_rate_limit_window_seconds: float = Field(default=60.0, gt=0)

    # --- Audit storage (JSONL; database arrives in Phase 6) ------------------
    audit_log_path: str = Field(default="audit/audit-trail.jsonl")

    # --- Logging ------------------------------------------------------------
    log_level: str = Field(default="INFO")

    # --- Persistence (used from Phase 2 onward) ------------------------------
    database_url: str = Field(default="sqlite:///./agentswarm.db")

    @field_validator("llm_provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        provider = value.strip().lower()
        if provider not in SUPPORTED_LLM_PROVIDERS:
            supported = ", ".join(SUPPORTED_LLM_PROVIDERS)
            raise ValueError(f"LLM_PROVIDER must be one of: {supported} (got '{value}')")
        return provider

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"LOG_LEVEL must be a standard level name (got '{value}')")
        return level


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached process-wide settings instance.

    Cached so repeated calls (every agent, every request) do not re-read the
    environment. Tests can call ``get_settings.cache_clear()`` after monkey-
    patching environment variables.
    """
    return Settings()
