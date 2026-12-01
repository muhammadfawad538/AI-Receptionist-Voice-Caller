"""Unit tests proving the calls routes require a session but NOT a CSRF
token (M9) — they're read-only, so CSRF protection would be pointless
overhead, not an extra safeguard. No real database: `session_factory` is
overridden to `None` so these can't pass by accident via a real query.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from dispatch.api.auth.security import create_session_token
from dispatch.api.dependencies import get_session_factory
from dispatch.api.main import create_app
from dispatch.config import Settings, get_settings

pytestmark = pytest.mark.asyncio

_SETTINGS = Settings(_env_file=None, jwt_secret_key="unit-test-secret")  # type: ignore[call-arg]


@pytest.fixture
def app() -> FastAPI:
    built = create_app()
    built.state.engine = None
    built.dependency_overrides[get_settings] = lambda: _SETTINGS
    built.dependency_overrides[get_session_factory] = lambda: None
    return built


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _issue_cookie() -> str:
    token, _csrf_token = create_session_token(
        user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="operator", settings=_SETTINGS
    )
    return token


async def test_list_calls_requires_a_session(client: httpx.AsyncClient) -> None:
    response = await client.get("/calls")
    assert response.status_code == 401


async def test_list_calls_succeeds_with_a_session_and_no_csrf_token(
    client: httpx.AsyncClient,
) -> None:
    """503 (no DB), not 403 — proves no CSRF check runs on a read."""
    client.cookies.set(_SETTINGS.jwt_cookie_name, _issue_cookie())
    response = await client.get("/calls")
    assert response.status_code == 503


async def test_get_call_requires_a_session(client: httpx.AsyncClient) -> None:
    response = await client.get(f"/calls/{uuid.uuid4()}")
    assert response.status_code == 401


async def test_get_call_succeeds_with_a_session_and_no_csrf_token(
    client: httpx.AsyncClient,
) -> None:
    client.cookies.set(_SETTINGS.jwt_cookie_name, _issue_cookie())
    response = await client.get(f"/calls/{uuid.uuid4()}")
    assert response.status_code == 503
