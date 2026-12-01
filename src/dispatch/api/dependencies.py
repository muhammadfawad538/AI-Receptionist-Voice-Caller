"""Typed FastAPI dependencies.

`request.app.state.engine` works, but `state` is Starlette's dynamic
bag-of-attributes — every access is untyped `Any`, so a typo in the
attribute name would silently return `None` at runtime instead of failing
`mypy --strict`. This wraps that one access point so every route gets it
back typed, and there's exactly one place that knows where the engine
actually lives.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dispatch.guardrails.rate_limit import RateLimiter


def get_engine(request: Request) -> AsyncEngine | None:
    """`None` means no database is configured (see `create_app`'s lifespan) —
    callers decide what that means for them (e.g. `/health/ready` reports
    "not_configured" rather than crashing).
    """
    engine: AsyncEngine | None = getattr(request.app.state, "engine", None)
    return engine


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession] | None:
    """Same `None`-means-not-configured contract as `get_engine` above."""
    factory: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state, "session_factory", None
    )
    return factory


def get_rate_limiter(request: Request) -> RateLimiter | None:
    """`None` here means "no limiter wired into this app at all" (e.g. a
    bare test app) — handled the same fail-open way `RateLimiter` itself
    already handles "Upstash not configured" (see guardrails/rate_limit.py).
    """
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    return limiter


def client_ip(request: Request) -> str:
    """Best-effort client identifier for rate limiting (M9). Trusts the
    FIRST `X-Forwarded-For` entry when present — safe specifically because
    our deploy target (Cloud Run, docs/adr/0017) is the only thing able to
    set that header in front of this app; it's not a generally-safe thing
    to trust from an arbitrary client. Falls back to the raw socket peer
    for local/dev runs with no proxy in front, and to a constant when
    neither is available (e.g. ASGI test transports with no real socket).
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client is not None else "unknown"
