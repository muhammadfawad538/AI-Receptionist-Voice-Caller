"""Integration tests for M4's side-effecting and read-only tools, against
the REAL database — same reasoning as test_rls.py: the guarantees that
matter here (an atomic slot claim, a DB-enforced idempotency key) can't be
proven by a fake session, only by Postgres actually enforcing them.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.db.models import (
    AvailabilitySlot,
    Call,
    Customer,
    Job,
    PriceBookItem,
    Property,
    Technician,
    Tenant,
)
from dispatch.db.tenant import tenant_session
from dispatch.tools.approval import get_approval_decision, request_approval
from dispatch.tools.availability import check_availability
from dispatch.tools.booking import book_technician
from dispatch.tools.quote import get_quote
from dispatch.tools.schemas import (
    ApprovalNotFoundError,
    BookingRequest,
    CheckAvailabilityRequest,
    QuoteRequest,
    RequestApprovalRequest,
    SkuNotFoundError,
    SlotAlreadyBookedError,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class _Fixture:
    def __init__(
        self,
        *,
        tenant_id: uuid.UUID,
        job_id: uuid.UUID,
        skilled_tech_id: uuid.UUID,
        unskilled_tech_id: uuid.UUID,
        open_slot_id: uuid.UUID,
        already_booked_slot_id: uuid.UUID,
        sku: str,
    ) -> None:
        self.tenant_id = tenant_id
        self.job_id = job_id
        self.skilled_tech_id = skilled_tech_id
        self.unskilled_tech_id = unskilled_tech_id
        self.open_slot_id = open_slot_id
        self.already_booked_slot_id = already_booked_slot_id
        self.sku = sku


@pytest_asyncio.fixture
async def seeded(session_factory: async_sessionmaker[AsyncSession]):
    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"M4 Tools Test Tenant {uuid.uuid4()}")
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
            address_line1="123 Main St",
            city="Portland",
            state="OR",
            postal_code="97201",
        )
        session.add(property_)
        await session.flush()

        call = Call(tenant_id=tenant_id, customer_id=customer.id)
        session.add(call)
        await session.flush()

        job = Job(tenant_id=tenant_id, call_id=call.id, property_id=property_.id, status="quoted")
        session.add(job)
        await session.flush()

        skilled_tech = Technician(
            tenant_id=tenant_id, full_name="Skilled Tech", skills=["hvac"], is_active=True
        )
        unskilled_tech = Technician(
            tenant_id=tenant_id, full_name="Unskilled Tech", skills=["plumbing"], is_active=True
        )
        session.add_all([skilled_tech, unskilled_tech])
        await session.flush()

        now = datetime.now(UTC)
        open_slot = AvailabilitySlot(
            tenant_id=tenant_id,
            technician_id=skilled_tech.id,
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=2),
            is_booked=False,
        )
        already_booked_slot = AvailabilitySlot(
            tenant_id=tenant_id,
            technician_id=skilled_tech.id,
            starts_at=now + timedelta(days=1, hours=3),
            ends_at=now + timedelta(days=1, hours=5),
            is_booked=True,
        )
        session.add_all([open_slot, already_booked_slot])
        await session.flush()

        sku = f"HVAC-FILTER-{uuid.uuid4().hex[:8]}"
        price_item = PriceBookItem(
            tenant_id=tenant_id, sku=sku, description="16x20 pleated filter", unit_price="24.99"
        )
        session.add(price_item)
        await session.flush()

        fixture = _Fixture(
            tenant_id=tenant_id,
            job_id=job.id,
            skilled_tech_id=skilled_tech.id,
            unskilled_tech_id=unskilled_tech.id,
            open_slot_id=open_slot.id,
            already_booked_slot_id=already_booked_slot.id,
            sku=sku,
        )

    try:
        yield fixture
    finally:
        async with tenant_session(session_factory, tenant_id) as session:
            # Explicit statements, not a table name interpolated into SQL
            # text, even though this list is fixed and not user input —
            # same habit as dispatch.db.tenant's own bound-parameter
            # reasoning: the right default regardless of this specific
            # case's actual risk.
            params = {"id": str(tenant_id)}
            await session.execute(text("DELETE FROM approvals WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM bookings WHERE tenant_id = :id"), params)
            await session.execute(
                text("DELETE FROM availability_slots WHERE tenant_id = :id"), params
            )
            await session.execute(text("DELETE FROM technicians WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM jobs WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
            await session.execute(
                text("DELETE FROM price_book_items WHERE tenant_id = :id"), params
            )
            await session.execute(text("DELETE FROM properties WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM customers WHERE tenant_id = :id"), params)
        async with session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)}
            )


async def test_get_quote_returns_the_real_price_book_item(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        result = await get_quote(session, QuoteRequest(tenant_id=seeded.tenant_id, sku=seeded.sku))

    assert result.sku == seeded.sku
    assert str(result.unit_price) == "24.99"


async def test_get_quote_raises_for_an_unknown_sku(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        with pytest.raises(SkuNotFoundError):
            await get_quote(session, QuoteRequest(tenant_id=seeded.tenant_id, sku="NO-SUCH-SKU"))


async def test_check_availability_excludes_booked_slots_and_unskilled_technicians(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        result = await check_availability(
            session,
            CheckAvailabilityRequest(
                tenant_id=seeded.tenant_id,
                required_skill="hvac",
                earliest=datetime.now(UTC),
            ),
        )

    slot_ids = {s.slot_id for s in result.slots}
    assert seeded.open_slot_id in slot_ids
    assert seeded.already_booked_slot_id not in slot_ids
    assert all(s.technician_id == seeded.skilled_tech_id for s in result.slots)


async def test_check_availability_respects_required_skill(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        result = await check_availability(
            session,
            CheckAvailabilityRequest(
                tenant_id=seeded.tenant_id,
                required_skill="electrical",  # neither seeded technician has this
                earliest=datetime.now(UTC),
            ),
        )

    assert result.slots == []


async def test_book_technician_creates_a_booking_and_claims_the_slot(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        result = await book_technician(
            session,
            BookingRequest(
                tenant_id=seeded.tenant_id,
                job_id=seeded.job_id,
                technician_id=seeded.skilled_tech_id,
                slot_id=seeded.open_slot_id,
                idempotency_key=f"test-book-{uuid.uuid4()}",
            ),
        )

    assert result.was_newly_created is True
    assert result.status == "confirmed"


async def test_retrying_the_same_idempotency_key_returns_the_same_booking(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    """The core guarantee from docs/adr/0010: an LLM/network retry of the
    exact same request must not create a second booking.
    """
    key = f"test-retry-{uuid.uuid4()}"

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        first = await book_technician(
            session,
            BookingRequest(
                tenant_id=seeded.tenant_id,
                job_id=seeded.job_id,
                technician_id=seeded.skilled_tech_id,
                slot_id=seeded.open_slot_id,
                idempotency_key=key,
            ),
        )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        second = await book_technician(
            session,
            BookingRequest(
                tenant_id=seeded.tenant_id,
                job_id=seeded.job_id,
                technician_id=seeded.skilled_tech_id,
                slot_id=seeded.open_slot_id,
                idempotency_key=key,
            ),
        )

    assert first.booking_id == second.booking_id
    assert first.was_newly_created is True
    assert second.was_newly_created is False


async def test_a_different_request_cannot_claim_an_already_claimed_slot(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    """Proves the atomic conditional UPDATE, not just the idempotency
    key, is what protects a slot — a genuinely DIFFERENT booking attempt
    (different idempotency_key) for a slot someone else already claimed
    must fail, not silently double-book the technician.
    """
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        await book_technician(
            session,
            BookingRequest(
                tenant_id=seeded.tenant_id,
                job_id=seeded.job_id,
                technician_id=seeded.skilled_tech_id,
                slot_id=seeded.open_slot_id,
                idempotency_key=f"test-first-claim-{uuid.uuid4()}",
            ),
        )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        with pytest.raises(SlotAlreadyBookedError):
            await book_technician(
                session,
                BookingRequest(
                    tenant_id=seeded.tenant_id,
                    job_id=seeded.job_id,
                    technician_id=seeded.skilled_tech_id,
                    slot_id=seeded.open_slot_id,
                    idempotency_key=f"test-second-claim-{uuid.uuid4()}",
                ),
            )


async def test_request_approval_creates_a_pending_approval(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        result = await request_approval(
            session,
            RequestApprovalRequest(
                tenant_id=seeded.tenant_id,
                job_id=seeded.job_id,
                kind="emergency_dispatch",
                payload={"reason": "customer reports a gas smell"},
            ),
        )

    assert result.status == "pending"


async def test_get_approval_decision_reflects_a_pending_approval_until_a_human_decides(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    """request_approval and get_approval_decision are the only two
    functions this tool module exposes — neither of them can mark an
    approval decided. A human deciding it (simulated here with a direct
    DB write, standing in for the operator dashboard M9 will build) is
    the only path from pending to approved; this test proves the tool
    layer faithfully reports whichever state is actually in the DB,
    rather than caching or assuming anything about it.
    """
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        created = await request_approval(
            session,
            RequestApprovalRequest(
                tenant_id=seeded.tenant_id,
                job_id=seeded.job_id,
                kind="discount",
                payload={"percent_off": 20},
            ),
        )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        still_pending = await get_approval_decision(session, seeded.tenant_id, created.approval_id)
    assert still_pending.status == "pending"
    assert still_pending.decided_at is None

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        # Stands in for the operator dashboard (M9) making the actual
        # human decision — a direct write, deliberately NOT going through
        # this tool module, which has no function capable of it.
        await session.execute(
            text("UPDATE approvals SET status = 'approved', decided_at = now() WHERE id = :id"),
            {"id": str(created.approval_id)},
        )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        decided = await get_approval_decision(session, seeded.tenant_id, created.approval_id)
    assert decided.status == "approved"
    assert decided.decided_at is not None


async def test_get_approval_decision_raises_for_an_unknown_id(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        with pytest.raises(ApprovalNotFoundError):
            await get_approval_decision(session, seeded.tenant_id, uuid.uuid4())
