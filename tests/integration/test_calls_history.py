"""Integration tests against the real database for the operator
dashboard's read-only call history (M9).

Proves tenant isolation the same way test_approvals_decision.py does: an
operator looking up another tenant's call gets 404, not 403 — RLS hides
the row rather than revealing it exists under a tenant they can't touch.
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
from dispatch.db.models import Call, CallTurn, Customer, Tenant, User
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


class _TenantFixture:
    def __init__(self, tenant_id: uuid.UUID, email: str, call_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.email = email
        self.call_id = call_id


@pytest_asyncio.fixture
async def two_tenant_call_fixtures(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[_TenantFixture, _TenantFixture]]:
    tenants = [
        await _create_tenant(session_factory, f"Calls Test Tenant {uuid.uuid4()}") for _ in range(2)
    ]

    fixtures: list[_TenantFixture] = []
    for i, tenant in enumerate(tenants):
        email = f"operator-{uuid.uuid4()}@example.com"
        async with tenant_session(session_factory, tenant.id) as session:
            user = User(
                tenant_id=tenant.id,
                email=email,
                password_hash=hash_password(_PASSWORD),
                full_name="Test Operator",
                role="operator",
            )
            customer = Customer(tenant_id=tenant.id, phone_number="+15550009999")
            session.add_all([user, customer])
            await session.flush()

            call = Call(tenant_id=tenant.id, customer_id=customer.id, status="completed")
            session.add(call)
            await session.flush()

            session.add_all(
                [
                    CallTurn(
                        tenant_id=tenant.id,
                        call_id=call.id,
                        turn_index=0,
                        role="caller",
                        content=f"Tenant {i} turn zero",
                    ),
                    CallTurn(
                        tenant_id=tenant.id,
                        call_id=call.id,
                        turn_index=1,
                        role="agent",
                        content=f"Tenant {i} turn one",
                    ),
                ]
            )
            await session.flush()

            fixtures.append(_TenantFixture(tenant.id, email, call.id))

    try:
        yield fixtures[0], fixtures[1]
    finally:
        for tenant in tenants:
            async with tenant_session(session_factory, tenant.id) as session:
                await session.execute(
                    text("DELETE FROM call_turns WHERE tenant_id = :tid"),
                    {"tid": str(tenant.id)},
                )
                await session.execute(
                    text("DELETE FROM calls WHERE tenant_id = :tid"), {"tid": str(tenant.id)}
                )
                await session.execute(
                    text("DELETE FROM customers WHERE tenant_id = :tid"), {"tid": str(tenant.id)}
                )
                await session.execute(
                    text("DELETE FROM users WHERE tenant_id = :tid"), {"tid": str(tenant.id)}
                )
            await _delete_tenant(session_factory, tenant.id)


@pytest.fixture
def app(session_factory: async_sessionmaker[AsyncSession]) -> FastAPI:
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


async def _login(client: httpx.AsyncClient, email: str) -> None:
    response = await client.post("/auth/login", json={"email": email, "password": _PASSWORD})
    assert response.status_code == 200


async def test_list_calls_shows_only_own_tenants_calls(
    client: httpx.AsyncClient, two_tenant_call_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    tenant_a, tenant_b = two_tenant_call_fixtures
    await _login(client, tenant_a.email)

    response = await client.get("/calls")

    assert response.status_code == 200
    call_ids = {row["call_id"] for row in response.json()}
    assert str(tenant_a.call_id) in call_ids
    assert str(tenant_b.call_id) not in call_ids


async def test_get_call_returns_turns_in_order(
    client: httpx.AsyncClient, two_tenant_call_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    tenant_a, _tenant_b = two_tenant_call_fixtures
    await _login(client, tenant_a.email)

    response = await client.get(f"/calls/{tenant_a.call_id}")

    assert response.status_code == 200
    body = response.json()
    assert [t["turn_index"] for t in body["turns"]] == [0, 1]
    assert body["turns"][0]["content"] == "Tenant 0 turn zero"


async def test_get_call_for_another_tenant_is_404(
    client: httpx.AsyncClient, two_tenant_call_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    tenant_a, tenant_b = two_tenant_call_fixtures
    await _login(client, tenant_a.email)

    response = await client.get(f"/calls/{tenant_b.call_id}")

    assert response.status_code == 404
