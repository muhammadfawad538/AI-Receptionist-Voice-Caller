"""Unit tests for the auth dependencies (M9, docs/adr/0017) — no database
needed, since both dependencies only ever touch the request's cookie/header
and a Settings object, never the DB.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI

from dispatch.api.auth.dependencies import get_current_operator, require_csrf
from dispatch.api.auth.security import SessionClaims, create_session_token
from dispatch.config import Settings, get_settings

pytestmark = pytest.mark.asyncio

_SETTINGS = Settings(_env_file=None, jwt_secret_key="unit-test-secret")  # type: ignore[call-arg]


@pytest.fixture
def app() -> FastAPI:
    built = FastAPI()
    built.dependency_overrides[get_settings] = lambda: _SETTINGS

    @built.get("/whoami")
    async def whoami(operator: SessionClaims = Depends(get_current_operator)) -> dict[str, str]:
        return {"user_id": str(operator.user_id)}

    @built.post("/mutate")
    async def mutate(_operator: SessionClaims = Depends(require_csrf)) -> dict[str, bool]:
        return {"ok": True}

    return built


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _issue_token() -> tuple[str, str]:
    return create_session_token(
        user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="operator", settings=_SETTINGS
    )


async def test_whoami_rejects_missing_cookie(client: httpx.AsyncClient) -> None:
    response = await client.get("/whoami")
    assert response.status_code == 401


async def test_whoami_accepts_valid_cookie(client: httpx.AsyncClient) -> None:
    token, _ = _issue_token()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)
    response = await client.get("/whoami")
    assert response.status_code == 200


async def test_whoami_rejects_tampered_cookie(client: httpx.AsyncClient) -> None:
    token, _ = _issue_token()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token + "tampered")
    response = await client.get("/whoami")
    assert response.status_code == 401


async def test_mutate_rejects_missing_csrf_header(client: httpx.AsyncClient) -> None:
    token, _ = _issue_token()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)
    response = await client.post("/mutate")
    assert response.status_code == 403


async def test_mutate_rejects_wrong_csrf_header(client: httpx.AsyncClient) -> None:
    token, _csrf_token = _issue_token()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)
    response = await client.post("/mutate", headers={"X-CSRF-Token": "not-the-right-token"})
    assert response.status_code == 403


async def test_mutate_accepts_matching_csrf_header(client: httpx.AsyncClient) -> None:
    token, csrf_token = _issue_token()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)
    response = await client.post("/mutate", headers={"X-CSRF-Token": csrf_token})
    assert response.status_code == 200
