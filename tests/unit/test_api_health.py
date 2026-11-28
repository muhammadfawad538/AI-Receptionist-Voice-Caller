"""Unit tests for the health endpoints and the error envelope — no real
database needed. The app's lifespan normally creates a real engine, which
we never want in a unit test, so these tests build the app without running
its lifespan and set `app.state.engine` directly instead.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from dispatch.api.main import create_app

pytestmark = pytest.mark.asyncio


@pytest.fixture
def app() -> FastAPI:
    """The app, with its engine left unset (None) by default — same state
    as "no database configured", which `create_engine()` would raise on
    during the real lifespan. Tests set `app.state.engine` explicitly when
    they need a (fake) one.
    """
    built = create_app()
    built.state.engine = None
    return built


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    # raise_app_exceptions=False: Starlette's ServerErrorMiddleware always
    # re-raises an unhandled exception after sending its response (so an
    # ASGI server can log it) — ASGITransport defaults to also surfacing
    # that into the test process, which would otherwise make a 500 look
    # like a client-side crash instead of a response we can assert on.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_liveness_never_touches_the_database(client: httpx.AsyncClient) -> None:
    """Liveness must succeed even with no engine at all — that's the entire
    point of separating it from readiness.
    """
    response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readiness_reports_not_configured_with_no_engine(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "not_configured"}


async def test_readiness_reports_ok_when_ping_succeeds(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    app.state.engine = object()  # any non-None sentinel; ping() itself is mocked below
    with patch("dispatch.api.health.ping", new=AsyncMock(return_value=True)):
        response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_readiness_reports_degraded_without_leaking_the_real_error(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    """The real exception message must never reach the response body —
    only "error", logged server-side, per docs principle in api/errors.py.
    """
    app.state.engine = object()
    with patch(
        "dispatch.api.health.ping",
        new=AsyncMock(side_effect=RuntimeError("super secret connection string detail")),
    ):
        response = await client.get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body == {"status": "degraded", "database": "error"}
    assert "secret" not in response.text


async def test_unhandled_exception_returns_safe_envelope_not_a_stack_trace(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    """A route that raises an unexpected exception must return the fixed
    generic envelope, with a request_id, never the real exception message.
    """

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail: table users, column email")

    response = await client.get("/boom")
    assert response.status_code == 500
    body = response.json()
    assert body["error"] == "internal_error"
    assert body["message"] == "An unexpected error occurred."
    assert body["request_id"] is not None
    assert "internal detail" not in response.text
    assert "users" not in response.text


async def test_request_id_header_is_present_and_matches_error_body(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/health/live")
    assert "X-Request-ID" in response.headers

    response_404 = await client.get("/does-not-exist")
    assert response_404.status_code == 404
    body = response_404.json()
    assert body["request_id"] == response_404.headers["X-Request-ID"]
