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
    # Opt-in, paid, OFF by default — the one deliberate exception to this
    # project's $0-budget constraint (docs/adr/0023), used only to record
    # a clean demo on a day the free tiers are rate-limited/slow. Same
    # enable-by-presence pattern as the two free providers: unset means
    # "not used," never a separate feature flag to remember to flip back.
    openai_api_key: SecretStr | None = Field(default=None)
    # One HTTP call hanging must not hang its caller forever — same
    # reasoning as db_command_timeout_seconds (docs/adr/0007).
    llm_request_timeout_seconds: float = 20.0
    # Deliberately no hardcoded default: both providers deprecate/retire
    # model names often (confirmed while building this module — several
    # "obvious" model names were already retired), and a stale hardcoded
    # default would fail in a way that looks like our code is broken
    # rather than "the model name is outdated". Check
    # console.groq.com/docs/models and ai.google.dev/gemini-api/docs/models
    # for current names, or query each provider's /models listing endpoint.
    groq_fast_model: str | None = None
    gemini_fast_model: str | None = None
    openai_fast_model: str | None = None

    # --- Database (M1) ---
    # Table-OWNER connection. Used only by Alembic (DDL, RLS policy
    # management needs ownership privileges). The running app must NOT use
    # this one — see app_database_url below and docs/adr/0005.
    database_url: SecretStr | None = Field(default=None)
    # Least-privilege app connection (a role without BYPASSRLS). This is
    # what the running app and RLS-dependent tests connect with.
    app_database_url: SecretStr | None = Field(default=None)
    # Default True: many home networks advertise IPv6 (DNS AAAA records)
    # that isn't actually routable, and asyncio has no Happy-Eyeballs
    # fallback, so a black-holed IPv6 address burns the full connect
    # timeout before IPv4 is ever tried. See docs/adr/0004. Set False on a
    # deployment platform with working IPv6.
    force_ipv4_dns: bool = True
    # A single query hanging forever (lock contention, a stuck Neon
    # compute) must not hang the request/health-check forever with it.
    # asyncpg enforces this per-command. See docs/adr/0007.
    db_command_timeout_seconds: float = 10.0
    # Deliberately explicit, not left at SQLAlchemy's implicit defaults
    # (pool_size=5, max_overflow=10) — a small, low-traffic demo on a free
    # Postgres tier with its own connection cap should not silently grow a
    # 15-connection pool per engine. Revisit once real concurrency (M4/M5)
    # gives an actual number to size against.
    db_pool_size: int = 5
    db_max_overflow: int = 5

    # --- Rate limiting (M7, docs/adr/0015) ---
    # Optional, same pattern as the LLM provider keys above: fails OPEN
    # (no rate limiting, clearly logged) rather than refusing to start,
    # since this is a portfolio deployment where Upstash may not be set
    # up yet — a missing guardrail that's visible beats a crash.
    upstash_redis_rest_url: str | None = Field(default=None)
    upstash_redis_rest_token: SecretStr | None = Field(default=None)
    # Per-tenant, not global (see the M7 learning-log entry on why): one
    # tenant's spike must not exhaust the free-tier LLM budget every
    # other tenant depends on.
    rate_limit_requests_per_window: int = 20
    rate_limit_window_seconds: int = 60

    # --- Tracing (M8, docs/adr/0016) ---
    # Optional, same fail-gracefully pattern as every other provider in
    # this project — committed to the stack since M0 (ADR 0001) and never
    # actually wired in until now. Langfuse Cloud's EU region by default;
    # US-region accounts need LANGFUSE_HOST set explicitly.
    langfuse_public_key: str | None = Field(default=None)
    langfuse_secret_key: SecretStr | None = Field(default=None)
    langfuse_host: str = "https://cloud.langfuse.com"

    # --- Operator auth (M9, docs/adr/0017) ---
    # Optional, same fail-visibly pattern as the other providers: the auth
    # router raises a clear AuthNotConfiguredError at request time rather
    # than the process refusing to start, so the rest of the API stays up
    # if this hasn't been provisioned yet.
    jwt_secret_key: SecretStr | None = Field(default=None)
    jwt_cookie_name: str = "dispatch_session"
    jwt_access_token_minutes: int = 60
    # Comma-separated, not a JSON list: a human editing .env shouldn't have
    # to get JSON-array syntax right for a one-line config value. The
    # dashboard (a separate origin from this API — Vite dev server locally,
    # Cloudflare Pages in production per docs/adr/0017) needs its exact
    # origin allow-listed; `allow_credentials=True` (required for the
    # session cookie) makes a wildcard origin invalid per the CORS spec
    # anyway, so there's no permissive default to fall back to.
    cors_allowed_origins: str = "http://localhost:5173"

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide Settings singleton.

    Cached so settings are parsed/validated exactly once per process, and so
    tests can override it via `get_settings.cache_clear()` + monkeypatched env.
    """
    return Settings()
