"""Integration tests for load_property_memory — against the REAL
database. Same reasoning as test_rls.py / test_call_turns.py: the
cross-tenant guarantee can only be proven by Postgres actually
enforcing it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.db.models import Call, Customer, Equipment, Job, Property, Tenant
from dispatch.db.tenant import tenant_session
from dispatch.memory.customer_memory import load_property_memory

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class _Fixture:
    def __init__(self, *, tenant_id: uuid.UUID, property_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.property_id = property_id


async def _create_tenant_and_property(
    session_factory: async_sessionmaker[AsyncSession], name: str
) -> _Fixture:
    async with session_factory() as session, session.begin():
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.flush()
        tenant_id = tenant.id

    async with tenant_session(session_factory, tenant_id) as session:
        customer = Customer(
            tenant_id=tenant_id, phone_number=f"+1555{uuid.uuid4().int % 10**7:07d}"
        )
        session.add(customer)
        await session.flush()

        property_ = Property(
            tenant_id=tenant_id,
            customer_id=customer.id,
            address_line1="1 Test St",
            city="Portland",
            state="OR",
            postal_code="97201",
        )
        session.add(property_)
        await session.flush()
        property_id = property_.id

    return _Fixture(tenant_id=tenant_id, property_id=property_id)


async def _cleanup(session_factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID) -> None:
    async with tenant_session(session_factory, tenant_id) as session:
        params = {"id": str(tenant_id)}
        await session.execute(text("DELETE FROM jobs WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM equipment WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM properties WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM customers WHERE tenant_id = :id"), params)
    async with session_factory() as session, session.begin():
        await session.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)})


@pytest_asyncio.fixture
async def fresh_property(session_factory: async_sessionmaker[AsyncSession]):
    fixture = await _create_tenant_and_property(
        session_factory, f"Memory Test Tenant {uuid.uuid4()}"
    )
    try:
        yield fixture
    finally:
        await _cleanup(session_factory, fixture.tenant_id)


@pytest_asyncio.fixture
async def property_with_history(session_factory: async_sessionmaker[AsyncSession]):
    fixture = await _create_tenant_and_property(
        session_factory, f"Memory Test Tenant {uuid.uuid4()}"
    )

    async with tenant_session(session_factory, fixture.tenant_id) as session:
        session.add(
            Equipment(
                tenant_id=fixture.tenant_id,
                property_id=fixture.property_id,
                equipment_type="furnace",
                manufacturer="Carrier",
                model_number="59SC5",
                install_year=2019,
            )
        )
        call = Call(tenant_id=fixture.tenant_id)
        session.add(call)
        await session.flush()
        session.add(
            Job(
                tenant_id=fixture.tenant_id,
                call_id=call.id,
                property_id=fixture.property_id,
                diagnosis_summary="Dirty filter was restricting airflow, replaced.",
                status="booked",
            )
        )

    try:
        yield fixture
    finally:
        await _cleanup(session_factory, fixture.tenant_id)


async def test_a_property_with_no_history_returns_none(
    session_factory: async_sessionmaker[AsyncSession], fresh_property: _Fixture
) -> None:
    async with tenant_session(session_factory, fresh_property.tenant_id) as session:
        memory = await load_property_memory(
            session, fresh_property.tenant_id, fresh_property.property_id
        )

    assert memory is None


async def test_a_property_with_history_returns_a_hedged_summary(
    session_factory: async_sessionmaker[AsyncSession], property_with_history: _Fixture
) -> None:
    async with tenant_session(session_factory, property_with_history.tenant_id) as session:
        memory = await load_property_memory(
            session, property_with_history.tenant_id, property_with_history.property_id
        )

    assert memory is not None
    assert "may be outdated" in memory  # the actual hedge, not settled fact
    assert "furnace" in memory
    assert "Carrier" in memory
    assert "Dirty filter was restricting airflow" in memory


async def test_a_tenant_cannot_see_another_tenants_property_memory(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    tenant_a = await _create_tenant_and_property(
        session_factory, f"Memory Test Tenant A {uuid.uuid4()}"
    )
    tenant_b = await _create_tenant_and_property(
        session_factory, f"Memory Test Tenant B {uuid.uuid4()}"
    )
    try:
        async with tenant_session(session_factory, tenant_a.tenant_id) as session:
            session.add(
                Equipment(
                    tenant_id=tenant_a.tenant_id,
                    property_id=tenant_a.property_id,
                    equipment_type="water_heater",
                    manufacturer="Rheem",
                )
            )

        # Tenant B's own session querying tenant A's property_id must see
        # nothing — RLS, not application-level filtering, is what's
        # actually being proven here.
        async with tenant_session(session_factory, tenant_b.tenant_id) as session:
            memory = await load_property_memory(session, tenant_b.tenant_id, tenant_a.property_id)

        assert memory is None
    finally:
        await _cleanup(session_factory, tenant_a.tenant_id)
        await _cleanup(session_factory, tenant_b.tenant_id)


async def test_only_recent_jobs_up_to_the_cap_are_included(
    session_factory: async_sessionmaker[AsyncSession], fresh_property: _Fixture
) -> None:
    async with tenant_session(session_factory, fresh_property.tenant_id) as session:
        call = Call(tenant_id=fresh_property.tenant_id)
        session.add(call)
        await session.flush()
        for i in range(7):
            session.add(
                Job(
                    tenant_id=fresh_property.tenant_id,
                    call_id=call.id,
                    property_id=fresh_property.property_id,
                    diagnosis_summary=f"job number {i}",
                    status="booked",
                    created_at=datetime.now(UTC) - timedelta(days=i),
                )
            )

    async with tenant_session(session_factory, fresh_property.tenant_id) as session:
        memory = await load_property_memory(
            session, fresh_property.tenant_id, fresh_property.property_id
        )

    assert memory is not None
    mentioned = sum(f"job number {i}" in memory for i in range(7))
    assert mentioned <= 5
