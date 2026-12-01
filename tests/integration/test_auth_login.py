"""Integration tests for login/logout against the real database. Proves
the unscoped email lookup (docs/adr/0017) actually finds the right row
through RLS, and the full cookie/CSRF round-trip works end to end — not
just the pure functions in security.py.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.api.auth.security import hash_password
from dispatch.api.main import create_app
from dispatch.config import get_settings
from dispatch.db.models import Tenant, User
from dispatch.db.tenant import tenant_session

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_PASSWORD = "correct-horse-battery-staple"


async def _create_tenant(session_factory: async_sessionmaker[AsyncSession], name: str) -> Tenant:
    async with session_factory() as session, session.begin():
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.flush()
        await session.refresh(tenant)
        return tenant


async def _delete_tenant(
    session_factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> None:
    async with session_factory() as session, session.begin():
        await session.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)})


@pytest_asyncio.fixture
async def operator(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[str, uuid.UUID, uuid.UUID]]:
    tenant = await _create_tenant(session_factory, f"Auth Test Tenant {uuid.uuid4()}")
    email = f"operator-{uuid.uuid4()}@example.com"

    async with tenant_session(session_factory, tenant.id) as session:
        user = User(
            tenant_id=tenant.id,
            email=email,
            password_hash=hash_password(_PASSWORD),
            full_name="Test Operator",
            role="operator",
        )
        session.add(user)
        await session.flush()
        await session.refresh(user)
        user_id = user.id

    try:
        yield email, user_id, tenant.id
    finally:
        # Within the tenant's own context, same reasoning as test_rls.py's
        # cleanup: FORCE RLS applies to deletes too, so this can't be done
        # from an unscoped session.
        async with tenant_session(session_factory, tenant.id) as session:
            await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": str(user_id)})
        await _delete_tenant(session_factory, tenant.id)


@pytest.fixture
def app(session_factory: async_sessionmaker[AsyncSession]) -> FastAPI:
    """Built without running the real lifespan (same pattern as
    tests/unit/test_api_health.py) — only `session_factory` is wired in,
    since that's the only app.state piece the auth router reads.
    """
    built = create_app()
    built.state.session_factory = session_factory
    return built


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture(autouse=True)
def _require_jwt_configured() -> None:
    if get_settings().jwt_secret_key is None:
        pytest.skip("JWT_SECRET_KEY not set — see .env.example.")


async def test_login_succeeds_and_sets_cookie(
    client: httpx.AsyncClient, operator: tuple[str, uuid.UUID, uuid.UUID]
) -> None:
    email, user_id, tenant_id = operator
    response = await client.post("/auth/login", json={"email": email, "password": _PASSWORD})

    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == str(user_id)
    assert body["tenant_id"] == str(tenant_id)
    assert body["role"] == "operator"
    assert body["csrf_token"]
    assert get_settings().jwt_cookie_name in response.cookies


async def test_login_rejects_wrong_password(
    client: httpx.AsyncClient, operator: tuple[str, uuid.UUID, uuid.UUID]
) -> None:
    email, _user_id, _tenant_id = operator
    response = await client.post("/auth/login", json={"email": email, "password": "wrong"})
    assert response.status_code == 401


async def test_login_rejects_unknown_email(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/auth/login", json={"email": "nobody-at-all@example.com", "password": "whatever"}
    )
    assert response.status_code == 401


async def test_logout_requires_matching_csrf_token(
    client: httpx.AsyncClient, operator: tuple[str, uuid.UUID, uuid.UUID]
) -> None:
    email, _user_id, _tenant_id = operator
    login_response = await client.post("/auth/login", json={"email": email, "password": _PASSWORD})
    csrf_token = login_response.json()["csrf_token"]

    no_csrf = await client.post("/auth/logout")
    assert no_csrf.status_code == 403

    wrong_csrf = await client.post("/auth/logout", headers={"X-CSRF-Token": "wrong"})
    assert wrong_csrf.status_code == 403

    with_csrf = await client.post("/auth/logout", headers={"X-CSRF-Token": csrf_token})
    assert with_csrf.status_code == 204
    assert get_settings().jwt_cookie_name not in with_csrf.cookies
