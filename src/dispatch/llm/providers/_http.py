"""Shared HTTP error translation for provider adapters.

Both adapters make an HTTP call and need the exact same translation: a
timeout, a connection failure, or a non-2xx status are all
`ProviderUnavailableError` — transient, provider-side, and exactly what the
gateway's retry/fallback logic (T3/T4) responds to. Factored out once so
neither adapter can drift from this contract by accident.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager

import httpx

from dispatch.llm.types import ProviderUnavailableError

_HTTP_ERROR_STATUS_THRESHOLD = 400


async def post_json_or_raise(
    provider_name: str,
    send: Callable[[], Awaitable[httpx.Response]],
) -> dict[str, object]:
    """Run an HTTP POST, translating every failure mode into
    `ProviderUnavailableError`, and return the parsed JSON body on success.
    """
    try:
        response = await send()
    except httpx.TimeoutException as exc:
        raise ProviderUnavailableError(provider_name, f"request timed out: {exc}") from exc
    except httpx.TransportError as exc:
        raise ProviderUnavailableError(provider_name, f"transport error: {exc}") from exc

    if response.status_code >= _HTTP_ERROR_STATUS_THRESHOLD:
        # Includes 429 (rate limited) — our actual, current, real-world
        # constraint on a free tier, not a hypothetical. The gateway's
        # circuit breaker and fallback chain are what respond to this.
        raise ProviderUnavailableError(
            provider_name, f"HTTP {response.status_code}: {response.text[:500]}"
        )

    body: dict[str, object] = response.json()
    return body


async def stream_lines_or_raise(
    provider_name: str,
    open_stream: Callable[[], AbstractAsyncContextManager[httpx.Response]],
) -> AsyncIterator[str]:
    """Open a streaming HTTP POST, yielding raw response lines (SSE-style
    `data: ...` lines, for the providers we have). Same failure-mode
    translation as `post_json_or_raise` for anything before the first
    line — a timeout, a connection error, or a non-2xx status all become
    `ProviderUnavailableError`. A failure mid-stream (after some lines
    already yielded) still raises it, but by then a caller may already
    have produced partial output — see `StreamingLLMProvider`'s docstring.
    """
    try:
        async with open_stream() as response:
            if response.status_code >= _HTTP_ERROR_STATUS_THRESHOLD:
                body = await response.aread()
                raise ProviderUnavailableError(
                    provider_name,
                    f"HTTP {response.status_code}: {body[:500].decode('utf-8', errors='replace')}",
                )
            async for line in response.aiter_lines():
                yield line
    except httpx.TimeoutException as exc:
        raise ProviderUnavailableError(provider_name, f"request timed out: {exc}") from exc
    except httpx.TransportError as exc:
        raise ProviderUnavailableError(provider_name, f"transport error: {exc}") from exc
