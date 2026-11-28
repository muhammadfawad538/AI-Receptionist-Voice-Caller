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
from sqlalchemy.ext.asyncio import AsyncEngine


def get_engine(request: Request) -> AsyncEngine | None:
    """`None` means no database is configured (see `create_app`'s lifespan) —
    callers decide what that means for them (e.g. `/health/ready` reports
    "not_configured" rather than crashing).
    """
    engine: AsyncEngine | None = getattr(request.app.state, "engine", None)
    return engine
