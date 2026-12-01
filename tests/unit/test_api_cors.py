"""Unit tests for the dashboard's CORS allow-list (M9, docs/adr/0017): the
dashboard is now a separate origin from this API, and `allow_credentials`
being on means a wildcard origin isn't a legal fallback — this has to be
an exact allow-list, enforced correctly.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from dispatch.api.main import create_app
from dispatch.config import get_settings

pytestmark = pytest.mark.asyncio


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS", "http://localhost:5173,https://dashboard.example.com"
    )
    get_settings.cache_clear()
    try:
        built = create_app()
        built.state.engine = None
        return built
    finally:
        get_settings.cache_clear()


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_allowed_origin_gets_the_cors_header(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live", headers={"Origin": "https://dashboard.example.com"})
    assert response.headers.get("access-control-allow-origin") == "https://dashboard.example.com"


async def test_unlisted_origin_gets_no_cors_header(client: httpx.AsyncClient) -> None:
    """The request itself still succeeds (CORS is enforced by the BROWSER
    reading this header, not by the server blocking the request) — the
    guarantee is that an unlisted origin's page can't read the response.
    """
    response = await client.get("/health/live", headers={"Origin": "https://evil.example.com"})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
