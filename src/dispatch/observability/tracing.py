"""Langfuse tracing — optional, same fail-gracefully pattern as every
other provider in this project. Closes two things at once (docs/adr/0016):
the M0 stack commitment (ADR 0001) that was never actually wired in, and
M7's own deferred finding — a per-call span carries exactly the detail a
shared log event name can't (a genuine outage vs. a misconfiguration).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from langfuse import Langfuse

from dispatch.config import Settings

_SpanType = Literal["span", "generation"]


def build_langfuse_client(settings: Settings) -> Langfuse | None:
    """`None` when unconfigured — every call site uses `traced_span` the
    same way regardless, never checking this directly (see `traced_span`).
    """
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        return None
    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        host=settings.langfuse_host,
    )


@asynccontextmanager
async def traced_span(
    client: Langfuse | None,
    name: str,
    *,
    as_type: _SpanType = "span",
    **kwargs: Any,
) -> AsyncIterator[Any]:
    """A no-op span when `client` is None, so a call site never has to
    branch on whether tracing is configured — it just always uses this.
    """
    if client is None:
        yield None
        return

    # Sync `with`, deliberately — Langfuse's span context manager only
    # supports the sync protocol (confirmed live: `async with` raises
    # TypeError). That's fine here: starting/ending a span is local
    # bookkeeping, not I/O — the actual network send happens via
    # Langfuse's own background batching, not synchronously here.
    with client.start_as_current_observation(name=name, as_type=as_type, **kwargs) as span:
        yield span
