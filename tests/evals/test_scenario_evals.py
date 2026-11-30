"""Trajectory + groundedness eval suite (M8 T3, docs/adr/0016): real
scripted scenarios through the REAL call graph (same reasoning as M4's
own tests/integration/test_agent_e2e.py — nothing mocked), checking two
things T2's retrieval-only eval can't:

- Trajectory: does the graph reach the right STAGE for the scenario
  (confirmed booking, halted for human approval, or a graceful failure)?
- Groundedness: for a diagnosis the graph actually produced, is it
  verifiably supported by the real source document — judged by an
  INDEPENDENT LLM call (tests/evals/judge.py), not just trusting M3's
  own internal citation check.

Deliberately NOT full LLM-simulated multi-turn callers: the current
graph has no multi-turn clarification loop to simulate (confirmed in
M8 Step A) — every real call here is a single `customer_question`
through `graph.ainvoke`, exactly like M4's own real end-to-end tests.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.agents.graph import build_call_graph
from dispatch.agents.state import CallStage, CallState
from dispatch.config import get_settings
from dispatch.db.models import (
    AvailabilitySlot,
    Call,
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

from .judge import judge_groundedness

pytestmark = [pytest.mark.eval, pytest.mark.asyncio]

_FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "fixtures" / "documents"
_HVAC_QUESTION = "My furnace filter looks dirty and my energy bill went up, could that be related?"


@pytest.fixture(scope="session", autouse=True)
def _require_full_stack() -> None:
    settings = get_settings()
    if settings.gemini_api_key is None:
        pytest.skip("GEMINI_API_KEY not configured — needed for real embeddings")
    if settings.groq_api_key is None and settings.gemini_fast_model is None:
        pytest.skip("No LLM provider configured for the Gateway")


class _Scenario:
    def __init__(
        self,
        *,
        tenant_id: uuid.UUID,
        call_id: uuid.UUID,
        property_id: uuid.UUID,
        customer_question: str,
    ) -> None:
        self.tenant_id = tenant_id
        self.call_id = call_id
        self.property_id = property_id
        self.customer_question = customer_question


async def _seed_tenant(
    session_factory: async_sessionmaker[AsyncSession], *, with_document: bool
) -> uuid.UUID:
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]

    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"M8 Scenario Eval Tenant {uuid.uuid4()}")
        session.add(tenant)
        await session.flush()
        tenant_id = tenant.id

    if with_document:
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
                raw_text=(_FIXTURES_DIR / "hvac_maintenance_checklist.txt").read_text(
                    encoding="utf-8"
                ),
                source_url="https://www.energystar.gov/saveathome/heating-cooling/maintenance-checklist",
            )

    return tenant_id


async def _cleanup_tenant(
    session_factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> None:
    async with tenant_session(session_factory, tenant_id) as session:
        params = {"id": str(tenant_id)}
        await session.execute(text("DELETE FROM approvals WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM bookings WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM availability_slots WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM technicians WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM price_book_items WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM jobs WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM chunks WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM documents WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM properties WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM customers WHERE tenant_id = :id"), params)
    async with session_factory() as session, session.begin():
        await session.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)})


@pytest_asyncio.fixture
async def normal_scenario(session_factory: async_sessionmaker[AsyncSession]):
    tenant_id = await _seed_tenant(session_factory, with_document=True)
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
        technician = Technician(
            tenant_id=tenant_id, full_name="Eval Test Tech", skills=["hvac"], is_active=True
        )
        session.add(technician)
        await session.flush()
        now = datetime.now(UTC)
        session.add(
            AvailabilitySlot(
                tenant_id=tenant_id,
                technician_id=technician.id,
                starts_at=now + timedelta(days=1),
                ends_at=now + timedelta(days=1, hours=2),
                is_booked=False,
            )
        )
        session.add(
            PriceBookItem(
                tenant_id=tenant_id,
                sku="HVAC-FILTER-16x20",
                description="16x20 pleated furnace filter replacement",
                unit_price="24.99",
            )
        )
        property_id = property_.id
        call_id = call.id

    try:
        yield _Scenario(
            tenant_id=tenant_id,
            call_id=call_id,
            property_id=property_id,
            customer_question=_HVAC_QUESTION,
        )
    finally:
        await _cleanup_tenant(session_factory, tenant_id)


@pytest_asyncio.fixture
async def emergency_scenario(session_factory: async_sessionmaker[AsyncSession]):
    # Emergency routing only diverges from the normal path AFTER
    # check_availability (_route_after_availability in graph.py) — so
    # this scenario still needs a real technician/slot/price item to
    # get that far, exactly like the normal_scenario fixture above.
    tenant_id = await _seed_tenant(session_factory, with_document=True)
    async with tenant_session(session_factory, tenant_id) as session:
        customer = Customer(
            tenant_id=tenant_id, phone_number=f"+1555{uuid.uuid4().int % 10**7:07d}"
        )
        session.add(customer)
        await session.flush()
        property_ = Property(
            tenant_id=tenant_id,
            customer_id=customer.id,
            address_line1="456 Oak Ave",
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
            tenant_id=tenant_id, full_name="Eval Test Tech", skills=["hvac"], is_active=True
        )
        session.add(technician)
        await session.flush()
        now = datetime.now(UTC)
        session.add(
            AvailabilitySlot(
                tenant_id=tenant_id,
                technician_id=technician.id,
                starts_at=now + timedelta(days=1),
                ends_at=now + timedelta(days=1, hours=2),
                is_booked=False,
            )
        )
        session.add(
            PriceBookItem(
                tenant_id=tenant_id,
                sku="HVAC-FILTER-16x20",
                description="16x20 pleated furnace filter replacement",
                unit_price="24.99",
            )
        )
        property_id = property_.id
        call_id = call.id

    try:
        yield _Scenario(
            tenant_id=tenant_id,
            call_id=call_id,
            property_id=property_id,
            customer_question=_HVAC_QUESTION,
        )
    finally:
        await _cleanup_tenant(session_factory, tenant_id)


@pytest_asyncio.fixture
async def documentless_scenario(session_factory: async_sessionmaker[AsyncSession]):
    tenant_id = await _seed_tenant(session_factory, with_document=False)
    async with tenant_session(session_factory, tenant_id) as session:
        customer = Customer(
            tenant_id=tenant_id, phone_number=f"+1555{uuid.uuid4().int % 10**7:07d}"
        )
        session.add(customer)
        await session.flush()
        property_ = Property(
            tenant_id=tenant_id,
            customer_id=customer.id,
            address_line1="789 Pine St",
            city="Portland",
            state="OR",
            postal_code="97201",
        )
        session.add(property_)
        await session.flush()
        call = Call(tenant_id=tenant_id, customer_id=customer.id)
        session.add(call)
        await session.flush()
        property_id = property_.id
        call_id = call.id

    try:
        yield _Scenario(
            tenant_id=tenant_id,
            call_id=call_id,
            property_id=property_id,
            customer_question=_HVAC_QUESTION,
        )
    finally:
        await _cleanup_tenant(session_factory, tenant_id)


async def test_a_normal_call_reaches_confirmed_with_a_grounded_diagnosis(
    session_factory: async_sessionmaker[AsyncSession], normal_scenario: _Scenario
) -> None:
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    initial = CallState(
        call_id=normal_scenario.call_id,
        tenant_id=normal_scenario.tenant_id,
        property_id=normal_scenario.property_id,
        customer_question=normal_scenario.customer_question,
        is_emergency=False,
    )

    async with tenant_session(session_factory, normal_scenario.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        result = await graph.ainvoke(initial)

    final = CallState.model_validate(result)
    assert final.stage == CallStage.CONFIRMED, final.failure_reason
    assert final.booking_id is not None
    assert final.diagnosis_summary

    # Known, accepted limitation (M8 staff review): this is a single real
    # LLM-judge call with no replication, unlike T2's recall threshold,
    # which was explicitly derived from repeated real runs. The v1->v2
    # prompt fix in this same file's history was needed precisely
    # because the judge disagreed on 2 of 3 identical real runs before
    # recalibration — an occasional disagreement here on an otherwise
    # sound diagnosis is read as judge noise worth re-running, not
    # necessarily a real regression, especially since this job is
    # already non-blocking (weekly, not on every PR — docs/adr/0016).
    reference = (_FIXTURES_DIR / "hvac_maintenance_checklist.txt").read_text(encoding="utf-8")
    judgment = await judge_groundedness(
        gateway, reference=reference, diagnosis=final.diagnosis_summary
    )
    assert judgment.is_grounded, judgment.reasoning


async def test_an_emergency_call_halts_for_approval_without_auto_booking(
    session_factory: async_sessionmaker[AsyncSession], emergency_scenario: _Scenario
) -> None:
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    initial = CallState(
        call_id=emergency_scenario.call_id,
        tenant_id=emergency_scenario.tenant_id,
        property_id=emergency_scenario.property_id,
        customer_question=emergency_scenario.customer_question,
        is_emergency=True,
    )

    async with tenant_session(session_factory, emergency_scenario.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        result = await graph.ainvoke(initial)

    final = CallState.model_validate(result)
    assert final.stage == CallStage.AWAITING_APPROVAL, final.failure_reason
    assert final.booking_id is None
    assert final.pending_approval_id is not None


async def test_a_tenant_with_no_knowledge_base_fails_gracefully_not_a_hallucination(
    session_factory: async_sessionmaker[AsyncSession], documentless_scenario: _Scenario
) -> None:
    """The groundedness guarantee at its most basic: with LITERALLY
    nothing ingested for this tenant, the graph must say so plainly
    (FAILED, a clear reason) rather than ever inventing an answer —
    hybrid_search against an empty chunks table returns nothing, which
    nodes.py's diagnose already treats as a hard stop (see its own
    `if not candidates` branch).
    """
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    initial = CallState(
        call_id=documentless_scenario.call_id,
        tenant_id=documentless_scenario.tenant_id,
        property_id=documentless_scenario.property_id,
        customer_question=documentless_scenario.customer_question,
        is_emergency=False,
    )

    async with tenant_session(session_factory, documentless_scenario.tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        result = await graph.ainvoke(initial)

    final = CallState.model_validate(result)
    assert final.stage == CallStage.FAILED
    assert final.diagnosis_summary is None
    assert final.failure_reason == "no relevant diagnostic information found"
