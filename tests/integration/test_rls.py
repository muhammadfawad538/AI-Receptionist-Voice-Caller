"""Integration tests against the REAL Neon database: prove tenant isolation
is enforced by Postgres itself, not just by application code that happens to
add the right WHERE clause today.

These are the tests that actually matter for docs/adr/0003's guarantee —
everything in the unit test suite can pass while RLS is silently broken
(e.g. FORCE ROW LEVEL SECURITY missing, or a typo in the policy expression).
Only a real database can tell us the policy actually does something.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.db.models import Customer, Tenant
from dispatch.db.tenant import tenant_session

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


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
    """Cleanup. `tenants` itself has no RLS (it's not owned by a tenant), so
    a plain unscoped session can delete it directly once its dependent rows
    (deleted by the caller, within their own tenant context) are gone.
    """
    async with session_factory() as session, session.begin():
        await session.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)})


@pytest_asyncio.fixture
async def two_tenants(session_factory: async_sessionmaker[AsyncSession]):
    tenant_a = await _create_tenant(session_factory, f"RLS Test Tenant A {uuid.uuid4()}")
    tenant_b = await _create_tenant(session_factory, f"RLS Test Tenant B {uuid.uuid4()}")
    try:
        yield tenant_a, tenant_b
    finally:
        await _delete_tenant(session_factory, tenant_a.id)
        await _delete_tenant(session_factory, tenant_b.id)


async def test_tenant_cannot_see_another_tenants_rows(
    session_factory: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    tenant_a, tenant_b = two_tenants

    async with tenant_session(session_factory, tenant_a.id) as session:
        customer_a = Customer(tenant_id=tenant_a.id, phone_number="+15550000001")
        session.add(customer_a)
        await session.flush()
        customer_a_id = customer_a.id

    async with tenant_session(session_factory, tenant_b.id) as session:
        customer_b = Customer(tenant_id=tenant_b.id, phone_number="+15550000002")
        session.add(customer_b)
        await session.flush()
        customer_b_id = customer_b.id

    # The core guarantee: a listing query from tenant A's context must show
    # ONLY tenant A's own customer — tenant B's row must not appear at all.
    async with tenant_session(session_factory, tenant_a.id) as session:
        rows = (await session.execute(select(Customer))).scalars().all()
        seen_ids = {row.id for row in rows}
        assert customer_a_id in seen_ids
        assert customer_b_id not in seen_ids

    # Stronger than a listing check: look up tenant B's row BY ITS EXACT ID
    # from tenant A's context. If this found it, RLS would be filtering
    # lists but not actually hiding the row, which is a meaningfully weaker
    # (and wrong) guarantee.
    async with tenant_session(session_factory, tenant_a.id) as session:
        found = await session.get(Customer, customer_b_id)
        assert found is None

    # Cleanup within each tenant's own context, so FORCE RLS doesn't block
    # the delete (see docs/adr/0003: even the table owner is subject to RLS).
    async with tenant_session(session_factory, tenant_a.id) as session:
        await session.execute(
            text("DELETE FROM customers WHERE id = :id"), {"id": str(customer_a_id)}
        )
    async with tenant_session(session_factory, tenant_b.id) as session:
        await session.execute(
            text("DELETE FROM customers WHERE id = :id"), {"id": str(customer_b_id)}
        )


async def test_unscoped_session_sees_zero_rows_not_every_tenants_rows(
    session_factory: async_sessionmaker[AsyncSession], two_tenants: tuple[Tenant, Tenant]
) -> None:
    """The exact scenario from M1 Step B Q2: a session that never sets the
    tenant context (e.g. a buggy background job) must fail CLOSED.
    """
    tenant_a, _tenant_b = two_tenants

    async with tenant_session(session_factory, tenant_a.id) as session:
        customer = Customer(tenant_id=tenant_a.id, phone_number="+15550000003")
        session.add(customer)
        await session.flush()
        customer_id = customer.id

    # Deliberately NOT using tenant_session — this is the "forgot to scope
    # it" bug, reproduced on purpose against the real database.
    async with session_factory() as session, session.begin():
        rows = (await session.execute(select(Customer))).scalars().all()
        assert rows == [], (
            "An unscoped session saw rows it should never see — RLS is not "
            "actually enforced (check FORCE ROW LEVEL SECURITY and the policy)."
        )

    async with tenant_session(session_factory, tenant_a.id) as session:
        await session.execute(
            text("DELETE FROM customers WHERE id = :id"), {"id": str(customer_id)}
        )
