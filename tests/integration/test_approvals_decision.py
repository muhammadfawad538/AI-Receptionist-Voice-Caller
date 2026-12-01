"""Integration tests against the real database for the HITL approval gate
(M9) — this is what M4 built `request_approval`/`get_approval_decision`
for, and what the dashboard finally closes.

Proves, against real RLS and a real conditional UPDATE:
1. The double-decision race (M9 Step B, Q1) — a second decision on an
   already-decided approval gets 409, never silently overwrites the first.
2. Tenant isolation — an operator can't decide (or even see) another
   tenant's approval, and it fails as 404 ("not found"), not 403
   ("forbidden") — RLS hides the row entirely rather than revealing it
   exists under another tenant.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.api.auth.security import hash_password
from dispatch.api.main import create_app
from dispatch.config import get_settings
from dispatch.db.models import Approval, Call, Customer, Job, Property, Tenant, User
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
    """One fully-wired tenant: an operator who can log in, and one pending
    approval with real Job/Call/Property/Customer rows behind it — the
    whole chain `Approval.job_id` actually points through.
    """

    def __init__(
        self, tenant_id: uuid.UUID, email: str, user_id: uuid.UUID, approval_id: uuid.UUID
    ) -> None:
        self.tenant_id = tenant_id
        self.email = email
        self.user_id = user_id
        self.approval_id = approval_id


@pytest_asyncio.fixture
async def two_tenant_fixtures(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[_TenantFixture, _TenantFixture]]:
    tenants = [
        await _create_tenant(session_factory, f"Approvals Test Tenant {uuid.uuid4()}")
        for _ in range(2)
    ]

    fixtures: list[_TenantFixture] = []
    for tenant in tenants:
        email = f"operator-{uuid.uuid4()}@example.com"
        async with tenant_session(session_factory, tenant.id) as session:
            user = User(
                tenant_id=tenant.id,
                email=email,
                password_hash=hash_password(_PASSWORD),
                full_name="Test Operator",
                role="operator",
            )
            customer = Customer(tenant_id=tenant.id, phone_number="+15550001234")
            session.add_all([user, customer])
            await session.flush()

            property_ = Property(
                tenant_id=tenant.id,
                customer_id=customer.id,
                address_line1="1 Test St",
                city="Testville",
                state="TS",
                postal_code="00000",
            )
            call = Call(tenant_id=tenant.id, customer_id=customer.id)
            session.add_all([property_, call])
            await session.flush()

            job = Job(
                tenant_id=tenant.id,
                call_id=call.id,
                property_id=property_.id,
                diagnosis_summary="Compressor replacement",
                quoted_amount=Decimal("1850.00"),
                status="quoted",
            )
            session.add(job)
            await session.flush()

            approval = Approval(
                tenant_id=tenant.id,
                job_id=job.id,
                kind="emergency_dispatch",
                payload={"reason": "no heat, overnight low 20F"},
            )
            session.add(approval)
            await session.flush()

            fixtures.append(_TenantFixture(tenant.id, email, user.id, approval.id))

    try:
        yield fixtures[0], fixtures[1]
    finally:
        for tenant in tenants:
            async with tenant_session(session_factory, tenant.id) as session:
                await session.execute(
                    text("DELETE FROM approvals WHERE tenant_id = :tid"), {"tid": str(tenant.id)}
                )
                await session.execute(
                    text("DELETE FROM jobs WHERE tenant_id = :tid"), {"tid": str(tenant.id)}
                )
                await session.execute(
                    text("DELETE FROM calls WHERE tenant_id = :tid"), {"tid": str(tenant.id)}
                )
                await session.execute(
                    text("DELETE FROM properties WHERE tenant_id = :tid"), {"tid": str(tenant.id)}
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


async def _login(client: httpx.AsyncClient, email: str) -> str:
    response = await client.post("/auth/login", json={"email": email, "password": _PASSWORD})
    assert response.status_code == 200
    csrf_token: str = response.json()["csrf_token"]
    return csrf_token


async def test_list_approvals_shows_job_context(
    client: httpx.AsyncClient, two_tenant_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    tenant_a, _tenant_b = two_tenant_fixtures
    await _login(client, tenant_a.email)

    response = await client.get("/approvals")

    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    assert rows[0]["approval_id"] == str(tenant_a.approval_id)
    assert rows[0]["diagnosis_summary"] == "Compressor replacement"
    assert rows[0]["quoted_amount"] == "1850.00"


async def test_decide_approves_and_records_who_decided(
    client: httpx.AsyncClient, two_tenant_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    tenant_a, _tenant_b = two_tenant_fixtures
    csrf_token = await _login(client, tenant_a.email)

    response = await client.post(
        f"/approvals/{tenant_a.approval_id}/decide",
        json={"decision": "approved"},
        headers={"X-CSRF-Token": csrf_token},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "approved"
    assert body["decided_by_user_id"] == str(tenant_a.user_id)
    assert body["decided_at"] is not None


async def test_second_decision_on_the_same_approval_gets_409_not_a_silent_overwrite(
    client: httpx.AsyncClient, two_tenant_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    tenant_a, _tenant_b = two_tenant_fixtures
    csrf_token = await _login(client, tenant_a.email)

    first = await client.post(
        f"/approvals/{tenant_a.approval_id}/decide",
        json={"decision": "approved"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert first.status_code == 200

    second = await client.post(
        f"/approvals/{tenant_a.approval_id}/decide",
        json={"decision": "rejected"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert second.status_code == 409

    # The first decision must still stand — "rejected" never won.
    listing = await client.get("/approvals")
    assert listing.json() == []


async def test_decide_on_nonexistent_approval_is_404(
    client: httpx.AsyncClient, two_tenant_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    tenant_a, _tenant_b = two_tenant_fixtures
    csrf_token = await _login(client, tenant_a.email)

    response = await client.post(
        f"/approvals/{uuid.uuid4()}/decide",
        json={"decision": "approved"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert response.status_code == 404


async def test_operator_cannot_decide_another_tenants_approval(
    client: httpx.AsyncClient, two_tenant_fixtures: tuple[_TenantFixture, _TenantFixture]
) -> None:
    """Tenant A's operator, given tenant B's real approval id, must get 404
    — not 403 — because RLS hides the row entirely rather than revealing
    it exists under a tenant this operator can't touch.
    """
    tenant_a, tenant_b = two_tenant_fixtures
    csrf_token = await _login(client, tenant_a.email)

    response = await client.post(
        f"/approvals/{tenant_b.approval_id}/decide",
        json={"decision": "approved"},
        headers={"X-CSRF-Token": csrf_token},
    )
    assert response.status_code == 404

    # Tenant B's approval must be untouched — still visible to ITS OWN
    # operator as pending.
    await client.post("/auth/logout", headers={"X-CSRF-Token": csrf_token})
    await _login(client, tenant_b.email)
    listing = await client.get("/approvals")
    assert len(listing.json()) == 1
    assert listing.json()[0]["approval_id"] == str(tenant_b.approval_id)
