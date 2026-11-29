"""Async database engine and session factory.

Design notes:
- `asyncpg` is the only driver we use (see docs/adr/0001): it's non-blocking,
  so a slow query suspends only the current call, not the whole event loop.
- `pool_pre_ping=True` matters specifically because our free-tier Postgres
  (Neon) scales to zero when idle and can silently drop pooled connections.
  Without pre-ping, the first query after a cold period would fail with a
  raw "connection closed" error instead of transparently reconnecting.
- Engine creation is separated from `Settings` validation: `Settings` stays
  usable (and testable) without a database configured at all, because not
  every process that reads config needs a DB. The DB dependency is only
  required at the point something actually tries to connect.
"""

from __future__ import annotations

import socket
from collections.abc import AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from dispatch.config import Settings, get_settings

# Query parameters that are meaningful to libpq-style clients (psql, psycopg)
# but not understood by asyncpg's own connect() — if left in the URL,
# SQLAlchemy's asyncpg dialect forwards them as connect() kwargs and asyncpg
# rejects them with a confusing TypeError. We strip them and configure SSL
# ourselves via `connect_args` instead.
_LIBPQ_ONLY_PARAMS = {"sslmode", "channel_binding"}


def normalize_database_url(raw_url: str) -> str:
    """Accept whatever a Postgres provider's dashboard gives you, verbatim.

    Handles:
    - `postgres://` or `postgresql://` -> `postgresql+asyncpg://` (SQLAlchemy
      needs the driver named explicitly in the URL scheme).
    - Strips libpq-only query params (sslmode, channel_binding) that asyncpg
      doesn't accept — SSL is instead passed via connect_args in
      `create_engine()`.
    """
    parts = urlsplit(raw_url)

    scheme = parts.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"

    kept_params = [(k, v) for k, v in parse_qsl(parts.query) if k not in _LIBPQ_ONLY_PARAMS]

    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(kept_params), parts.fragment))


class _DnsPatchState:
    """Mutable holder for whether the IPv4-only getaddrinfo patch is applied.

    A plain module-level `bool` would need `global` to mutate from inside
    `prefer_ipv4_dns`, which ruff (rightly) discourages — rebinding an
    attribute on an object avoids that without changing the behavior.
    """

    patched: bool = False


_dns_patch_state = _DnsPatchState()


def prefer_ipv4_dns() -> None:
    """Make `socket.getaddrinfo` return only IPv4 results, process-wide.

    Workaround for networks where IPv6 is advertised by DNS but not actually
    routable. asyncio's resolver has no Happy-Eyeballs fallback: it tries
    addresses in DNS order and lets each one hit its full connect timeout
    before trying the next, so one black-holed IPv6 address can make every
    DB connection attempt time out even though IPv4 works fine. See
    docs/adr/0004.

    This only changes which IP gets dialed. The hostname string itself still
    flows through unchanged to TLS (SNI/`server_hostname`), which matters
    because Neon's proxy routes connections by that hostname — connecting to
    a bare IP literal instead would break that routing.

    Idempotent: safe to call more than once, patches `socket.getaddrinfo`
    exactly once per process.
    """
    if _dns_patch_state.patched:
        return

    original_getaddrinfo = socket.getaddrinfo

    def _ipv4_only_getaddrinfo(
        host: bytes | str | None,
        port: bytes | str | int | None,
        family: int = 0,
        *rest: int,
    ) -> list[tuple[int, int, int, str, tuple[str, int] | tuple[str, int, int, int]]]:
        # *rest forwards (type, proto, flags) positionally without this
        # function's own signature having to shadow the builtin `type`.
        return original_getaddrinfo(host, port, socket.AF_INET, *rest)  # type: ignore[return-value]

    socket.getaddrinfo = _ipv4_only_getaddrinfo  # type: ignore[assignment]
    _dns_patch_state.patched = True


def _build_engine(raw_url: str, settings: Settings) -> AsyncEngine:
    if settings.force_ipv4_dns:
        prefer_ipv4_dns()

    url = normalize_database_url(raw_url)
    return create_async_engine(
        url,
        pool_pre_ping=True,  # survive Neon's scale-to-zero dropping idle connections
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        connect_args={
            "ssl": "require",
            # asyncpg enforces this per command: a hung query fails after
            # this many seconds instead of blocking the caller forever.
            # See docs/adr/0007.
            "command_timeout": settings.db_command_timeout_seconds,
            # Found live in M4 (docs/adr/0012): our connection string points
            # at Neon's `-pooler` endpoint (transaction-mode PgBouncer-style
            # pooling). asyncpg's default server-side prepared-statement
            # cache is a well-known incompatibility with that: a plan
            # cached against one physical backend connection can outlive
            # that backend's schema state (a DDL change, or the pooler
            # handing a different backend to the next logical connection),
            # surfacing as `InvalidCachedStatementError`. Disabling the
            # cache trades a small per-query planning cost — negligible
            # next to a round trip to the DB — for correctness against a
            # pooled endpoint we don't control the reassignment policy of.
            "statement_cache_size": 0,
        },
    )


def create_engine(settings: Settings | None = None) -> AsyncEngine:
    """The app's engine: a LEAST-PRIVILEGE role (APP_DATABASE_URL), the one
    the running application and all RLS-dependent code must use.

    Deliberately NOT `DATABASE_URL` — Neon's default owner role has
    BYPASSRLS, which makes Postgres ignore every RLS policy for it
    unconditionally, regardless of FORCE ROW LEVEL SECURITY. See
    docs/adr/0005. Using the owner role here would silently defeat the
    entire tenant-isolation guarantee from docs/adr/0003.
    """
    settings = settings or get_settings()
    if settings.app_database_url is None:
        raise ValueError(
            "APP_DATABASE_URL is not set. This must be a Postgres role WITHOUT "
            "BYPASSRLS (not Neon's default owner role) — see docs/adr/0005 and "
            ".env.example. Create a second role in your Postgres provider's "
            "dashboard and set APP_DATABASE_URL to its connection string."
        )
    return _build_engine(settings.app_database_url.get_secret_value(), settings)


def create_migrations_engine(settings: Settings | None = None) -> AsyncEngine:
    """Alembic's engine: the table-OWNER role (DATABASE_URL). DDL and RLS
    policy management (CREATE POLICY, ALTER TABLE ... FORCE ROW LEVEL
    SECURITY) need ownership privileges that the least-privilege app role
    intentionally does not have.
    """
    settings = settings or get_settings()
    if settings.database_url is None:
        raise ValueError(
            "DATABASE_URL is not set. Copy .env.example to .env and set DATABASE_URL "
            "to your Postgres connection string (e.g. from Neon's dashboard)."
        )
    return _build_engine(settings.database_url.get_secret_value(), settings)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """One sessionmaker per engine. `expire_on_commit=False`: we read attributes
    off committed objects (e.g. returning a booking's id after commit) without
    forcing a round-trip refresh for every field.
    """
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def ping(engine: AsyncEngine) -> bool:
    """A real round-trip to the database. Used by the health endpoint (M1 T5)
    to tell a Neon cold-start blip apart from a genuine outage.
    """
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return True


async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """One transaction per request: commit on success, roll back on any exception.
    This is the FastAPI dependency M1 T5 wires in via `Depends(...)`.
    """
    async with factory() as session, session.begin():
        yield session
