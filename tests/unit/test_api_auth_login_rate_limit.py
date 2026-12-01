"""Unit tests for login's rate-limit gate (M9, ticket T2). No real DB or
Upstash needed: the limiter is faked via dependency override, which also
lets us prove the gate runs BEFORE any database access (see router.py's
comment on why the order matters).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from dispatch.api.dependencies import get_rate_limiter, get_session_factory
from dispatch.api.main import create_app

pytestmark = pytest.mark.asyncio


class _AlwaysDenyLimiter:
    async def allow(self, key: str) -> bool:
        return False


class _AlwaysAllowLimiter:
    async def allow(self, key: str) -> bool:
        return True


@pytest.fixture
def app() -> FastAPI:
    built = create_app()
    built.state.engine = None
    # Deliberately NOT setting session_factory — if the rate-limit check
    # didn't short-circuit, login would hit the "database not configured"
    # 503 branch instead of ever reaching 429/401.
    built.dependency_overrides[get_session_factory] = lambda: None
    return built


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_login_blocked_when_rate_limiter_denies(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    app.dependency_overrides[get_rate_limiter] = _AlwaysDenyLimiter

    response = await client.post(
        "/auth/login", json={"email": "someone@example.com", "password": "whatever"}
    )

    assert response.status_code == 429


async def test_login_falls_through_to_db_check_when_rate_limiter_allows(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    """Proves the gate isn't just always-blocking: with the limiter
    allowing, login proceeds to the next real check (no DB configured).
    """
    app.dependency_overrides[get_rate_limiter] = _AlwaysAllowLimiter

    response = await client.post(
        "/auth/login", json={"email": "someone@example.com", "password": "whatever"}
    )

    assert response.status_code == 503


async def test_login_proceeds_when_no_limiter_is_configured(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    """No `app.state.rate_limiter` at all (e.g. lifespan never ran) must
    fail OPEN, same philosophy as every other optional provider here.
    """
    response = await client.post(
        "/auth/login", json={"email": "someone@example.com", "password": "whatever"}
    )

    assert response.status_code == 503
