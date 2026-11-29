"""T6: the real `_run_turn`, end to end — real DB, real Gemini
embeddings, real streaming Gateway, real sentence chunking. Same split
M3/M4 used for their own T5/T6: everything else in M5 tests with fakes
to isolate one piece (T1's streaming Gateway, T2's chunker, T3's
phrasing, T4's WebSocket protocol/barge-in mechanics); this is the one
place that proves they all work together for real.

Drives `_run_turn` directly rather than through a real WebSocket/ASGI
transport — a `TestClient`-based approach would run the app in its own
thread with its own event loop, which doesn't share the asyncpg
connections this test's own async fixtures create in THIS event loop.
T4's tests already prove the transport/protocol layer in isolation; this
file is specifically about the turn's real substance, not the socket.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.api.ws.call import _run_turn
from dispatch.config import get_settings
from dispatch.db.models import (
    AvailabilitySlot,
    Customer,
    PriceBookItem,
    Property,
    Technician,
    Tenant,
)
from dispatch.db.tenant import tenant_session
from dispatch.llm.factory import build_gateway
from dispatch.rag.embeddings import GeminiEmbeddingProvider
from dispatch.rag.ingestion import ingest_document

pytestmark = pytest.mark.integration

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


class _Fixture:
    def __init__(self, *, tenant_id: uuid.UUID, property_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.property_id = property_id


class _FakeWebSocket:
    """The one thing T6 fakes: the actual network socket. Everything
    downstream of it (the graph, the Gateway, the DB) is real.
    """

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)


@pytest_asyncio.fixture
async def seeded(session_factory: async_sessionmaker[AsyncSession]):
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]

    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"M5 Voice E2E Test Tenant {uuid.uuid4()}")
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

        technician = Technician(
            tenant_id=tenant_id, full_name="Voice E2E Test Tech", skills=["hvac"], is_active=True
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

        price_item = PriceBookItem(
            tenant_id=tenant_id,
            sku="HVAC-FILTER-16x20",
            description="16x20 pleated furnace filter replacement",
            unit_price="24.99",
        )
        session.add(price_item)
        await session.flush()

        fixture = _Fixture(tenant_id=tenant_id, property_id=property_.id)

    try:
        yield fixture
    finally:
        async with tenant_session(session_factory, tenant_id) as session:
            params = {"id": str(tenant_id)}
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
            # M6 (docs/adr/0014) made _run_turn actually write call_turns —
            # a Call row now has real children there, so it must be
            # deleted before calls to satisfy call_turns_call_id_fkey.
            await session.execute(text("DELETE FROM call_turns WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM properties WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM customers WHERE tenant_id = :id"), params)
        async with session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)}
            )


@pytest.mark.asyncio
async def test_a_real_turn_streams_a_real_phrased_response(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)
    ws = _FakeWebSocket()

    await _run_turn(
        ws,
        session_factory,
        gateway,
        embedder,
        call_id=uuid.uuid4(),
        tenant_id=seeded.tenant_id,
        property_id=seeded.property_id,
        is_emergency=False,
        transcript_text=_DIAGNOSTIC_QUESTION,
        turn_id="turn-1",
    )

    chunk_messages = [m for m in ws.sent if m["type"] == "response_chunk"]
    done_messages = [m for m in ws.sent if m["type"] == "response_done"]
    error_messages = [m for m in ws.sent if m["type"] == "error"]

    assert not error_messages, error_messages
    assert chunk_messages, "expected at least one real spoken sentence"
    assert all(m["turn_id"] == "turn-1" for m in chunk_messages)
    assert all(len(m["text"]) > 0 for m in chunk_messages)
    assert len(done_messages) == 1


@pytest.mark.asyncio
async def test_a_real_turn_can_be_cancelled_mid_flight(
    session_factory: async_sessionmaker[AsyncSession], seeded: _Fixture
) -> None:
    """The actual barge-in guarantee, proved against a REAL in-flight
    turn (real DB queries, real LLM calls) rather than T4's fake
    provider — cancelling must reach `_run_turn` as a genuine
    `asyncio.CancelledError`, not get swallowed, and the client must
    still hear a `response_cancelled` for the right turn_id.
    """
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)
    ws = _FakeWebSocket()

    task = asyncio.create_task(
        _run_turn(
            ws,
            session_factory,
            gateway,
            embedder,
            call_id=uuid.uuid4(),
            tenant_id=seeded.tenant_id,
            property_id=seeded.property_id,
            is_emergency=False,
            transcript_text=_DIAGNOSTIC_QUESTION,
            turn_id="turn-cancel",
        )
    )
    # A full real turn (diagnose + quote + availability + book, several
    # real LLM/embedding calls) takes many seconds — 1.5s reliably lands
    # while it's still genuinely in flight.
    await asyncio.sleep(1.5)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    cancelled_messages = [m for m in ws.sent if m["type"] == "response_cancelled"]
    assert len(cancelled_messages) == 1
    assert cancelled_messages[0]["turn_id"] == "turn-cancel"

    # The empirical check the review flagged: asyncpg is known to leave a
    # physical connection in a bad state when cancelled mid-query, and a
    # poisoned connection returned to the shared pool would affect a
    # LATER, UNRELATED call, not just this one. Running a full second
    # real turn immediately afterward, through the SAME pool, is the
    # actual proof — if cancellation corrupted a connection and it wasn't
    # discarded, this is very likely to surface it (several real queries,
    # a demo-sized pool with few connections to cycle through).
    ws2 = _FakeWebSocket()
    await _run_turn(
        ws2,
        session_factory,
        gateway,
        embedder,
        call_id=uuid.uuid4(),
        tenant_id=seeded.tenant_id,
        property_id=seeded.property_id,
        is_emergency=False,
        transcript_text=_DIAGNOSTIC_QUESTION,
        turn_id="turn-after-cancel",
    )
    error_messages = [m for m in ws2.sent if m["type"] == "error"]
    done_messages = [m for m in ws2.sent if m["type"] == "response_done"]
    assert not error_messages, error_messages
    assert len(done_messages) == 1
