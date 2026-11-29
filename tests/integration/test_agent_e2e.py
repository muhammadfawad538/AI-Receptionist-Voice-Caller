"""T6: the full M4 call graph, end to end, against the real stack —
same reasoning as M3's T5: every other agent test (routing, individual
tools) uses fakes or hand-built state to isolate one piece at a time.
This is the one place that proves the whole graph — real diagnosis, real
quote selection, real availability, real booking, and the actual
human-in-the-loop pause/resume — works together.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.agents.graph import build_call_graph
from dispatch.agents.state import CallStage, CallState
from dispatch.config import get_settings
from dispatch.db.models import (
    AvailabilitySlot,
    Booking,
    Call,
    Customer,
    Job,
    PriceBookItem,
    Property,
    Technician,
    Tenant,
)
from dispatch.db.tenant import tenant_session
from dispatch.llm.factory import build_gateway
from dispatch.rag.embeddings import GeminiEmbeddingProvider
from dispatch.rag.ingestion import ingest_document

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "fixtures" / "documents"
_DIAGNOSTIC_QUESTION = (
    "My furnace filter looks dirty and my energy bill went up, could that be related?"
)


@pytest.fixture(scope="session", autouse=True)
def _require_full_stack() -> None:
    settings = get_settings()
    if settings.gemini_api_key is None:
        pytest.skip("GEMINI_API_KEY not configured — needed for real embeddings")
    if settings.groq_api_key is None and settings.gemini_fast_model is None:
        pytest.skip("No LLM provider configured for the Gateway")


async def _reload_call_state(
    session_factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID, call_id: uuid.UUID
) -> CallState:
    """Reads `calls.state_snapshot` back from Postgres and rebuilds a
    `CallState` from THAT, not from any in-memory object a previous
    `ainvoke()` call happened to return. This is the actual guarantee
    docs/adr/0010 claims — a different process, with zero shared memory,
    resuming a call purely from what the database says — not just two
    `ainvoke()` calls in the same test function cooperating via a Python
    variable neither would have in production.
    """
    async with tenant_session(session_factory, tenant_id) as session:
        snapshot = (
            await session.execute(select(Call.state_snapshot).where(Call.id == call_id))
        ).scalar_one()
    return CallState.model_validate(snapshot)


class _Fixture:
    def __init__(
        self,
        *,
        tenant_id: uuid.UUID,
        call_id: uuid.UUID,
        property_id: uuid.UUID,
        technician_id: uuid.UUID,
        slot_id: uuid.UUID,
    ) -> None:
        self.tenant_id = tenant_id
        self.call_id = call_id
        self.property_id = property_id
        self.technician_id = technician_id
        self.slot_id = slot_id


@pytest_asyncio.fixture
async def seeded(session_factory: async_sessionmaker[AsyncSession]):
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]

    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"M4 E2E Test Tenant {uuid.uuid4()}")
        session.add(tenant)
        await session.flush()
        tenant_id = tenant.id

    async with tenant_session(session_factory, tenant_id) as session:
        await ingest_document(
            session,
            embedder,
            tenant_id=tenant_id,
            title="HVAC Seasonal Maintenance Checklist",
            doc_type="guide",
            equipment_type="furnace",
            version="2026",
            effective_date=date.today() - timedelta(days=30),
            raw_text=(_FIXTURES_DIR / "hvac_maintenance_checklist.txt").read_text(encoding="utf-8"),
            source_url="https://www.energystar.gov/saveathome/heating-cooling/maintenance-checklist",
        )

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

        technician = Technician(
            tenant_id=tenant_id, full_name="E2E Test Tech", skills=["hvac"], is_active=True
        )
        session.add(technician)
        await session.flush()

        now = datetime.now(UTC)
        slot = AvailabilitySlot(
            tenant_id=tenant_id,
            technician_id=technician.id,
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=2),
            is_booked=False,
        )
        session.add(slot)
        await session.flush()

        price_item = PriceBookItem(
            tenant_id=tenant_id,
            sku="HVAC-FILTER-16x20",
            description="16x20 pleated furnace filter replacement",
            unit_price="24.99",
        )
        session.add(price_item)
        await session.flush()

        fixture = _Fixture(
            tenant_id=tenant_id,
            call_id=call.id,
            property_id=property_.id,
            technician_id=technician.id,
            slot_id=slot.id,
        )

    try:
        yield fixture
    finally:
        async with tenant_session(session_factory, tenant_id) as session:
            params = {"id": str(tenant_id)}
            await session.execute(text("DELETE FROM approvals WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM bookings WHERE tenant_id = :id"), params)
            await session.execute(
                text("DELETE FROM availability_slots WHERE tenant_id = :id"), params
            )
            await session.execute(text("DELETE FROM technicians WHERE tenant_id = :id"), params)
            await session.execute(
                text("DELETE FROM price_book_items WHERE tenant_id = :id"), params
            )
            await session.execute(text("DELETE FROM jobs WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM chunks WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM documents WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM properties WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM customers WHERE tenant_id = :id"), params)
        async with session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)}
            )


async def test_a_normal_call_reaches_exactly_one_booking(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    initial = CallState(
        call_id=seeded.call_id,
        tenant_id=seeded.tenant_id,
        property_id=seeded.property_id,
        customer_question=_DIAGNOSTIC_QUESTION,
        is_emergency=False,
    )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        result = await graph.ainvoke(initial)

    final = CallState.model_validate(result)
    assert final.stage == CallStage.CONFIRMED, final.failure_reason
    assert final.booking_id is not None
    assert final.job_id is not None

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        count = (
            await session.execute(
                select(func.count()).select_from(Booking).where(Booking.job_id == final.job_id)
            )
        ).scalar_one()
    assert count == 1


async def test_an_emergency_call_halts_for_approval_and_resumes_once_a_human_decides(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    """The actual HITL guarantee from docs/adr/0010, proved live: an
    emergency must NOT reach booking on its own, no matter how many times
    the graph is re-invoked, until a human-recorded decision exists.
    """
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    initial = CallState(
        call_id=seeded.call_id,
        tenant_id=seeded.tenant_id,
        property_id=seeded.property_id,
        customer_question=_DIAGNOSTIC_QUESTION,
        is_emergency=True,
    )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        first_result = await graph.ainvoke(initial)
    after_first = CallState.model_validate(first_result)
    assert after_first.stage == CallStage.AWAITING_APPROVAL
    assert after_first.pending_approval_id is not None
    assert after_first.booking_id is None

    # Resume from a FRESH read of calls.state_snapshot, not the in-memory
    # object above — proves the persisted row is actually sufficient on
    # its own, the way a different process picking this call up would
    # have to rely on (see _reload_call_state's docstring).
    reloaded_pending = await _reload_call_state(session_factory, seeded.tenant_id, seeded.call_id)
    assert reloaded_pending.pending_approval_id == after_first.pending_approval_id

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        second_result = await graph.ainvoke(reloaded_pending)
    after_second = CallState.model_validate(second_result)
    assert after_second.stage == CallStage.AWAITING_APPROVAL
    assert after_second.booking_id is None

    # Stands in for the operator dashboard (M9) — a human decision,
    # deliberately NOT made through any function this graph exposes.
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        await session.execute(
            text("UPDATE approvals SET status = 'approved', decided_at = now() WHERE id = :id"),
            {"id": str(after_second.pending_approval_id)},
        )

    reloaded_approved = await _reload_call_state(session_factory, seeded.tenant_id, seeded.call_id)
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        final_result = await graph.ainvoke(reloaded_approved)
    final = CallState.model_validate(final_result)
    assert final.stage == CallStage.CONFIRMED, final.failure_reason
    assert final.booking_id is not None


async def test_resuming_an_already_booked_call_does_not_create_a_second_booking(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    """Proves the graph's OWN resume path is idempotent, not just the
    underlying booking tool (already covered in isolation by
    test_agent_tools.py). Hand-constructs a CallState already at the
    BOOKING stage to skip the expensive diagnose/quote LLM calls — this
    test is about the graph's resume mechanics, not RAG quality.
    """
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        job = Job(
            tenant_id=seeded.tenant_id,
            call_id=seeded.call_id,
            property_id=seeded.property_id,
            diagnosis_summary="pre-seeded for this test",
            quoted_amount="24.99",
            status="quoted",
        )
        session.add(job)
        await session.flush()
        job_id = job.id

    mid_flow_state = CallState(
        call_id=seeded.call_id,
        tenant_id=seeded.tenant_id,
        property_id=seeded.property_id,
        job_id=job_id,
        selected_slot_id=seeded.slot_id,
        selected_technician_id=seeded.technician_id,
        stage=CallStage.BOOKING,
    )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        first_result = await graph.ainvoke(mid_flow_state)
    after_first = CallState.model_validate(first_result)
    assert after_first.stage == CallStage.CONFIRMED
    assert after_first.booking_id is not None

    # Re-invoking the SAME already-confirmed state must not try to book
    # again at all (route_from_start ends immediately for CONFIRMED).
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        second_result = await graph.ainvoke(after_first)
    after_second = CallState.model_validate(second_result)
    assert after_second.booking_id == after_first.booking_id

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        count = (
            await session.execute(
                select(func.count()).select_from(Booking).where(Booking.job_id == job_id)
            )
        ).scalar_one()
    assert count == 1


async def test_retrying_book_from_a_stale_booking_stage_state_does_not_double_book(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    """The realistic retry this module actually needs to survive: a
    caller whose response was lost (e.g. a dropped connection) retries
    with its OWN copy of state still showing stage=BOOKING — never
    having seen the first attempt's CONFIRMED update at all. Unlike
    test_resuming_an_already_booked_call_does_not_create_a_second_booking
    (which short-circuits at route_from_start before `book` ever runs a
    second time), THIS test re-enters the `book` node itself twice,
    proving book_technician's idempotency_key protection holds at the
    graph level, not just in its own isolated tool test.
    """
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        job = Job(
            tenant_id=seeded.tenant_id,
            call_id=seeded.call_id,
            property_id=seeded.property_id,
            diagnosis_summary="pre-seeded for this test",
            quoted_amount="24.99",
            status="quoted",
        )
        session.add(job)
        await session.flush()
        job_id = job.id

    def _stale_booking_stage_state() -> CallState:
        # A fresh object each time, NOT the one a previous ainvoke()
        # returned — exactly what a caller that never saw the first
        # response would be holding on retry.
        return CallState(
            call_id=seeded.call_id,
            tenant_id=seeded.tenant_id,
            property_id=seeded.property_id,
            job_id=job_id,
            selected_slot_id=seeded.slot_id,
            selected_technician_id=seeded.technician_id,
            stage=CallStage.BOOKING,
        )

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        first_result = await graph.ainvoke(_stale_booking_stage_state())
    first = CallState.model_validate(first_result)
    assert first.stage == CallStage.CONFIRMED
    assert first.booking_id is not None

    # The retry: book() runs AGAIN, from stage=BOOKING again, exactly as
    # if the first response never reached the caller.
    async with tenant_session(session_factory, seeded.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        retry_result = await graph.ainvoke(_stale_booking_stage_state())
    retried = CallState.model_validate(retry_result)
    assert retried.stage == CallStage.CONFIRMED
    assert retried.booking_id == first.booking_id

    async with tenant_session(session_factory, seeded.tenant_id) as session:
        count = (
            await session.execute(
                select(func.count()).select_from(Booking).where(Booking.job_id == job_id)
            )
        ).scalar_one()
    assert count == 1
