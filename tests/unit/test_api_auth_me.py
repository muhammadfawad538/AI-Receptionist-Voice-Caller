"""Unit tests for `GET /auth/me` (M9) — restores dashboard session state
after a page reload. Pure JWT decode, no database, so these are unit, not
integration, tests.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from dispatch.api.auth.security import create_session_token
from dispatch.api.main import create_app
from dispatch.config import Settings, get_settings

pytestmark = pytest.mark.asyncio

_SETTINGS = Settings(_env_file=None, jwt_secret_key="unit-test-secret")  # type: ignore[call-arg]


@pytest.fixture
def app() -> FastAPI:
    built = create_app()
    built.state.engine = None
    built.dependency_overrides[get_settings] = lambda: _SETTINGS
    return built


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_me_requires_a_session(client: httpx.AsyncClient) -> None:
    response = await client.get("/auth/me")
    assert response.status_code == 401


async def test_me_echoes_the_same_csrf_token_the_session_already_carries(
    client: httpx.AsyncClient,
) -> None:
    user_id, tenant_id = uuid.uuid4(), uuid.uuid4()
    token, csrf_token = create_session_token(
        user_id=user_id, tenant_id=tenant_id, role="operator", settings=_SETTINGS
    )
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)

    response = await client.get("/auth/me")

    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == str(user_id)
    assert body["tenant_id"] == str(tenant_id)
    assert body["role"] == "operator"
    assert body["csrf_token"] == csrf_token
