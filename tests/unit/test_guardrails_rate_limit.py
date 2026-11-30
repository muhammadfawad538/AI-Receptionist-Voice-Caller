"""Unit tests for RateLimiter — fake HTTP transport, no real Upstash
needed. Proves the fail-open contract (docs/adr/0015): a rate limiter
that can take the system down when IT has a problem is a worse trade
than occasionally under-limiting.
"""

from __future__ import annotations

import httpx
import pytest

from dispatch.config import Settings
from dispatch.guardrails.rate_limit import RateLimiter


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg, arg-type]


@pytest.fixture(autouse=True)
def _isolated_from_real_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.asyncio
async def test_allows_everything_when_upstash_is_not_configured() -> None:
    limiter = RateLimiter(_settings())

    assert await limiter.allow("tenant-a") is True


@pytest.mark.asyncio
async def test_allows_a_request_under_the_limit() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=[{"result": 1}, {"result": 1}])
    )
    limiter = RateLimiter(
        _settings(
            upstash_redis_rest_url="https://fake.upstash.io",
            upstash_redis_rest_token="fake-token",  # noqa: S106
            rate_limit_requests_per_window=20,
        ),
        client=httpx.AsyncClient(transport=transport),
    )

    assert await limiter.allow("tenant-a") is True


@pytest.mark.asyncio
async def test_rejects_a_request_once_the_count_exceeds_the_limit() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=[{"result": 21}, {"result": 1}])
    )
    limiter = RateLimiter(
        _settings(
            upstash_redis_rest_url="https://fake.upstash.io",
            upstash_redis_rest_token="fake-token",  # noqa: S106
            rate_limit_requests_per_window=20,
        ),
        client=httpx.AsyncClient(transport=transport),
    )

    assert await limiter.allow("tenant-a") is False


@pytest.mark.asyncio
async def test_fails_open_when_upstash_itself_errors() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(503, text="down"))
    limiter = RateLimiter(
        _settings(
            upstash_redis_rest_url="https://fake.upstash.io",
            upstash_redis_rest_token="fake-token",  # noqa: S106
        ),
        client=httpx.AsyncClient(transport=transport),
    )

    assert await limiter.allow("tenant-a") is True


@pytest.mark.asyncio
async def test_fails_open_on_an_unexpected_response_shape() -> None:
    """Upstash returning something that doesn't match what this code
    expects must not crash the caller — fail open, same as any other
    transient failure.
    """
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"unexpected": True}))
    limiter = RateLimiter(
        _settings(
            upstash_redis_rest_url="https://fake.upstash.io",
            upstash_redis_rest_token="fake-token",  # noqa: S106
        ),
        client=httpx.AsyncClient(transport=transport),
    )

    assert await limiter.allow("tenant-a") is True


@pytest.mark.asyncio
async def test_fails_open_on_upstashs_own_documented_per_command_error_shape() -> None:
    """Upstash's REAL documented failure mode: a 200 OK whose pipeline
    response has {"error": ...} instead of {"result": ...} for a given
    command (e.g. a wrong-type or auth issue at the Redis level, not an
    HTTP-level failure) — a different shape than the generic malformed
    response above, and the one actually worth proving by name.
    """
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, json=[{"error": "WRONGTYPE Operation against a key"}, {"result": 1}]
        )
    )
    limiter = RateLimiter(
        _settings(
            upstash_redis_rest_url="https://fake.upstash.io",
            upstash_redis_rest_token="fake-token",  # noqa: S106
        ),
        client=httpx.AsyncClient(transport=transport),
    )

    assert await limiter.allow("tenant-a") is True


@pytest.mark.asyncio
async def test_different_tenants_get_different_keys() -> None:
    """The actual per-tenant guarantee from docs/adr/0015 — this test
    asserts on the REQUEST sent, since a fake transport can't maintain
    real server-side state across tenants the way real Upstash would.
    """
    seen_keys: list[str] = []

    def _capture(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        seen_keys.append(body)
        return httpx.Response(200, json=[{"result": 1}, {"result": 1}])

    transport = httpx.MockTransport(_capture)
    limiter = RateLimiter(
        _settings(
            upstash_redis_rest_url="https://fake.upstash.io",
            upstash_redis_rest_token="fake-token",  # noqa: S106
        ),
        client=httpx.AsyncClient(transport=transport),
    )

    await limiter.allow("tenant-a")
    await limiter.allow("tenant-b")

    assert "tenant-a" in seen_keys[0]
    assert "tenant-b" in seen_keys[1]
    assert seen_keys[0] != seen_keys[1]
