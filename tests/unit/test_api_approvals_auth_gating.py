"""Unit tests proving the approvals routes are wired to the RIGHT gate —
`list` needs only a session, `decide` needs a session AND a matching CSRF
token (M9, docs/adr/0017). No real database: `session_factory` is
overridden to `None` so these tests can't pass by accident because a real
query happened to succeed.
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


def _issue_cookie() -> tuple[str, str]:
    return create_session_token(
        user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="operator", settings=_SETTINGS
    )


async def test_list_approvals_requires_a_session(client: httpx.AsyncClient) -> None:
    response = await client.get("/approvals")
    assert response.status_code == 401


async def test_list_approvals_succeeds_with_a_session_but_no_csrf_token(
    client: httpx.AsyncClient,
) -> None:
    """GET is read-only — it must NOT require CSRF. Fails with 503 (no DB),
    not 403, which is exactly what proves no CSRF check ran.
    """
    token, _csrf_token = _issue_cookie()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)

    response = await client.get("/approvals")
    assert response.status_code == 503


async def test_decide_requires_a_session(client: httpx.AsyncClient) -> None:
    response = await client.post(f"/approvals/{uuid.uuid4()}/decide", json={"decision": "approved"})
    assert response.status_code == 401


async def test_decide_rejects_missing_csrf_token_even_with_a_valid_session(
    client: httpx.AsyncClient,
) -> None:
    token, _csrf_token = _issue_cookie()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)

    response = await client.post(f"/approvals/{uuid.uuid4()}/decide", json={"decision": "approved"})
    assert response.status_code == 403


async def test_decide_proceeds_past_csrf_with_a_matching_token(
    client: httpx.AsyncClient,
) -> None:
    """Fails with 503 (no DB), not 403 — proves the CSRF check passed and
    the request reached the actual decision logic.
    """
    token, csrf_token = _issue_cookie()
    client.cookies.set(_SETTINGS.jwt_cookie_name, token)

    response = await client.post(
        f"/approvals/{uuid.uuid4()}/decide",
        json={"decision": "approved"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert response.status_code == 503
