"""Typed, validated application settings.

All configuration enters the process through environment variables (12-factor).
Settings are validated once, at import/startup time, so a missing or malformed
value fails fast with a clear error instead of crashing deep inside a live call.

Secrets are typed as `SecretStr` so they never render in `repr()`, logs, or
error tracebacks as plain text.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    """Deployment environment. Changes defaults like log level and debug flags."""

    LOCAL = "local"
    CI = "ci"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """Process-wide configuration, loaded once from the environment / .env file.

    Every field here is a real runtime dependency of the app. Add a field only
    when some module actually reads `settings.<field>` — unused settings are
    dead weight and drift out of sync with `.env.example`.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="forbid",  # typo in .env -> fail fast, not silently ignored
    )

    environment: Environment = Environment.LOCAL
    log_level: str = "INFO"

    # --- LLM providers (free tiers; see docs/adr/0001) ---
    # Optional at this stage of M0: no LLM calls exist yet. They become
    # required (no default) once M2 (LLM gateway) actually uses them, so a
    # missing key fails startup instead of failing on the first real call.
    groq_api_key: SecretStr | None = Field(default=None)
    gemini_api_key: SecretStr | None = Field(default=None)

    # --- Database (M1) ---
    database_url: SecretStr | None = Field(default=None)


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide Settings singleton.

    Cached so settings are parsed/validated exactly once per process, and so
    tests can override it via `get_settings.cache_clear()` + monkeypatched env.
    """
    return Settings()
