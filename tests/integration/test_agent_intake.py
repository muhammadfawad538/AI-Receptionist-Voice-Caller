"""Integration tests for the INTAKE stage (docs/adr/0022) — the
multi-turn clarification step before diagnose/quote/book.

The turn-cap test deliberately fakes the Gateway (a real DB session, a
fake LLM): the whole point of the deterministic cap is that it holds
REGARDLESS of what the model says, so proving it needs a model that
always says "not enough" — not realistic real-provider behavior, which
would (correctly) resolve in 1-2 turns and never actually exercise the
cap. The other tests hit real providers, same as every other e2e test in
this module, and accept the LLM's own judgment on intent/completeness.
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
from dispatch.agents.nodes import CallNodes
from dispatch.agents.schemas import IntakeAssessment
from dispatch.agents.state import MAX_INTAKE_TURNS, CallStage, CallState
from dispatch.config import get_settings
from dispatch.db.models import AvailabilitySlot, Call, PriceBookItem, Technician, Tenant
from dispatch.db.tenant import tenant_session
from dispatch.llm.factory import build_gateway
from dispatch.llm.types import GenerationUsage, StructuredGenerationResult
from dispatch.rag.embeddings import GeminiEmbeddingProvider
from dispatch.rag.ingestion import ingest_document

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "fixtures" / "documents"


@pytest.fixture(scope="session", autouse=True)
def _require_full_stack() -> None:
    settings = get_settings()
    if settings.gemini_api_key is None:
        pytest.skip("GEMINI_API_KEY not configured — needed for real embeddings")
    if settings.groq_api_key is None and settings.gemini_fast_model is None:
        pytest.skip("No LLM provider configured for the Gateway")


class _AlwaysVagueGateway:
    """Stands in for a real Gateway (see module docstring) — every
    `generate_structured` call returns the SAME "not enough info yet"
    assessment, proving the deterministic turn cap is what ends the
    loop, not the model ever actually being satisfied.
    """

    async def generate_structured(
        self,
        *,
        task_type: object,
        messages: object,
        response_model: object,
        max_tokens: object = None,
    ) -> StructuredGenerationResult[IntakeAssessment]:
        return StructuredGenerationResult(
            data=IntakeAssessment(
                intent="support_ticket",
                has_enough_info=False,
                summary="caller has not said enough yet",
                follow_up_question="Can you tell me more about what's wrong?",
            ),
            provider="fake",
            model="fake",
            usage=GenerationUsage(),
        )


async def _make_tenant_and_call(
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


async def _delete_tenant(
    session_factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> None:
    async with tenant_session(session_factory, tenant_id) as session:
        params = {"id": str(tenant_id)}
        await session.execute(text("DELETE FROM bookings WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM jobs WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM availability_slots WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM technicians WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM price_book_items WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM chunks WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM documents WHERE tenant_id = :id"), params)
        await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
    async with session_factory() as session, session.begin():
        await session.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)})


async def test_deterministic_cap_ends_intake_even_when_the_model_never_says_enough(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """M9 Step B Q1/Q2, proved live: a caller who stays vague no matter
    how the question is rephrased still gets handed off after
    MAX_INTAKE_TURNS, never interrogated forever.
    """
    tenant_id, call_id = await _make_tenant_and_call(
        session_factory, f"Intake Cap Test Tenant {uuid.uuid4()}"
    )
    try:
        state = CallState(
            call_id=call_id,
            tenant_id=tenant_id,
            customer_question="it's just not working",
            is_emergency=False,
            # The real graph's `greet` node sets this before `intake` ever
            # runs (docs/adr/0022) — set by hand here since this test
            # calls `intake` directly, skipping `greet`.
            stage=CallStage.INTAKE,
        )
        fake_gateway = _AlwaysVagueGateway()

        for _ in range(MAX_INTAKE_TURNS):
            async with tenant_session(session_factory, tenant_id) as session:
                nodes = CallNodes(session, fake_gateway, embedder=None)  # type: ignore[arg-type]
                state = await nodes.intake(state)
            if state.stage != CallStage.INTAKE:
                break
            # Simulates the caller saying something else next turn —
            # same overwrite ws/call.py's `_load_or_init_state` does.
            state.customer_question = "still vague"

        assert state.stage != CallStage.INTAKE, "never progressed past the turn cap"
        assert state.intake_turns == MAX_INTAKE_TURNS
    finally:
        await _delete_tenant(session_factory, tenant_id)


@pytest_asyncio.fixture
async def it_company_seed(session_factory: async_sessionmaker[AsyncSession]):
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    tenant_id, call_id = await _make_tenant_and_call(
        session_factory, f"IT Intake E2E Test Tenant {uuid.uuid4()}"
    )

    async with tenant_session(session_factory, tenant_id) as session:
        await ingest_document(
            session,
            embedder,
            tenant_id=tenant_id,
            title="Company Services FAQ",
            doc_type="faq",
            version="1",
            effective_date=date.today(),
            raw_text=(_FIXTURES_DIR / "it_company_faq.txt").read_text(encoding="utf-8"),
        )

        technician = Technician(
            tenant_id=tenant_id, full_name="Test Specialist", skills=["general"], is_active=True
        )
        session.add(technician)
        await session.flush()

        now = datetime.now(UTC)
        session.add(
            AvailabilitySlot(
                tenant_id=tenant_id,
                technician_id=technician.id,
                starts_at=now + timedelta(days=1),
                ends_at=now + timedelta(days=1, minutes=30),
                is_booked=False,
            )
        )

        session.add(
            PriceBookItem(
                tenant_id=tenant_id,
                sku="SUPPORT-HOUR",
                description="One hour of existing-client technical support",
                unit_price="150.00",
            )
        )

    try:
        yield tenant_id, call_id
    finally:
        await _delete_tenant(session_factory, tenant_id)


async def test_general_inquiry_is_answered_with_no_quote_or_booking(
    session_factory: async_sessionmaker[AsyncSession],
    it_company_seed: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_id, call_id = it_company_seed
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    state = CallState(
        call_id=call_id,
        tenant_id=tenant_id,
        customer_question="What services does your company offer?",
        is_emergency=False,
    )

    async with tenant_session(session_factory, tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        result = await graph.ainvoke(state)

    final = CallState.model_validate(result)
    assert final.stage == CallStage.ANSWERED, final.failure_reason
    assert final.diagnosis_summary
    assert final.quoted_amount is None
    assert final.booking_id is None


async def test_discovery_call_booking_skips_diagnose_and_quote(
    session_factory: async_sessionmaker[AsyncSession],
    it_company_seed: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_id, call_id = it_company_seed
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]
    gateway = build_gateway(settings)

    state = CallState(
        call_id=call_id,
        tenant_id=tenant_id,
        customer_question=(
            "I'd like to book a free discovery call to talk about building a new mobile app "
            "for my small business. Any time tomorrow works for me."
        ),
        is_emergency=False,
    )

    async with tenant_session(session_factory, tenant_id) as session:
        graph = build_call_graph(session, gateway, embedder)
        result = await graph.ainvoke(state)

    final = CallState.model_validate(result)
    assert final.stage == CallStage.CONFIRMED, final.failure_reason
    assert final.booking_id is not None
    assert final.quoted_amount is None, "a free discovery call must never be quoted a price"
