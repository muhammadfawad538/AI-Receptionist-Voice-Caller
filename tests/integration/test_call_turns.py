"""Integration tests for record_call_turn — against the REAL database.
Same reasoning as test_rls.py: the guarantee that matters (a tenant
never sees another tenant's transcript) can only be proven by Postgres
actually enforcing it, not by a fake session.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.db.models import Call, CallTurn, Tenant
from dispatch.db.tenant import tenant_session
from dispatch.memory.turns import AGENT_ROLE, CALLER_ROLE, record_call_turn

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _create_tenant_and_call(
    session_factory: async_sessionmaker[AsyncSession], name: str
) -> tuple[uuid.UUID, uuid.UUID]:
    async with session_factory() as session, session.begin():
        tenant = Tenant(name=name)
        session.add(tenant)
        await session.flush()
        tenant_id = tenant.id

    async with tenant_session(session_factory, tenant_id) as session:
        call = Call(tenant_id=tenant_id)
        session.add(call)
        await session.flush()
        call_id = call.id

    return tenant_id, call_id


async def _cleanup(session_factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID) -> None:
    async with tenant_session(session_factory, tenant_id) as session:
        await session.execute(
            text("DELETE FROM call_turns WHERE tenant_id = :id"), {"id": str(tenant_id)}
        )
        await session.execute(
            text("DELETE FROM calls WHERE tenant_id = :id"), {"id": str(tenant_id)}
        )
    async with session_factory() as session, session.begin():
        await session.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)})


@pytest_asyncio.fixture
async def one_tenant(session_factory: async_sessionmaker[AsyncSession]):
    tenant_id, call_id = await _create_tenant_and_call(
        session_factory, f"Call Turns Test Tenant {uuid.uuid4()}"
    )
    try:
        yield tenant_id, call_id
    finally:
        await _cleanup(session_factory, tenant_id)


@pytest_asyncio.fixture
async def two_tenants(session_factory: async_sessionmaker[AsyncSession]):
    a = await _create_tenant_and_call(session_factory, f"Call Turns Test Tenant A {uuid.uuid4()}")
    b = await _create_tenant_and_call(session_factory, f"Call Turns Test Tenant B {uuid.uuid4()}")
    try:
        yield a, b
    finally:
        await _cleanup(session_factory, a[0])
        await _cleanup(session_factory, b[0])


async def test_record_call_turn_writes_a_real_row(
    session_factory: async_sessionmaker[AsyncSession], one_tenant: tuple[uuid.UUID, uuid.UUID]
) -> None:
    tenant_id, call_id = one_tenant

    async with tenant_session(session_factory, tenant_id) as session:
        await record_call_turn(
            session,
            tenant_id=tenant_id,
            call_id=call_id,
            turn_index=0,
            role=CALLER_ROLE,
            content="my furnace is making a weird noise",
        )

    async with tenant_session(session_factory, tenant_id) as session:
        row = (
            await session.execute(select(CallTurn).where(CallTurn.call_id == call_id))
        ).scalar_one()

    assert row.role == CALLER_ROLE
    assert row.content == "my furnace is making a weird noise"
    assert row.turn_index == 0


async def test_a_duplicate_turn_index_fails_loudly_not_silently(
    session_factory: async_sessionmaker[AsyncSession], one_tenant: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """The actual enforcement mechanism from docs/adr/0014: a retried
    write at the same index must not silently create a second row.
    """
    tenant_id, call_id = one_tenant

    async with tenant_session(session_factory, tenant_id) as session:
        await record_call_turn(
            session,
            tenant_id=tenant_id,
            call_id=call_id,
            turn_index=0,
            role=CALLER_ROLE,
            content="first",
        )

        with pytest.raises(IntegrityError):
            await record_call_turn(
                session,
                tenant_id=tenant_id,
                call_id=call_id,
                turn_index=0,
                role=CALLER_ROLE,
                content="duplicate",
            )


async def test_a_tenant_cannot_see_another_tenants_call_turns(
    session_factory: async_sessionmaker[AsyncSession],
    two_tenants: tuple[tuple[uuid.UUID, uuid.UUID], tuple[uuid.UUID, uuid.UUID]],
) -> None:
    (tenant_a, call_a), (tenant_b, call_b) = two_tenants

    async with tenant_session(session_factory, tenant_a) as session:
        await record_call_turn(
            session,
            tenant_id=tenant_a,
            call_id=call_a,
            turn_index=0,
            role=CALLER_ROLE,
            content="tenant A's caller said something private",
        )

    async with tenant_session(session_factory, tenant_b) as session:
        await record_call_turn(
            session,
            tenant_id=tenant_b,
            call_id=call_b,
            turn_index=0,
            role=AGENT_ROLE,
            content="tenant B's own, unrelated turn",
        )

    async with tenant_session(session_factory, tenant_a) as session:
        rows = (await session.execute(select(CallTurn))).scalars().all()
        contents = {row.content for row in rows}

    assert "tenant A's caller said something private" in contents
    assert "tenant B's own, unrelated turn" not in contents
