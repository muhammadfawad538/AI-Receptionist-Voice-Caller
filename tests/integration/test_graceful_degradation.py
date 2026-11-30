"""T4's proof: when every LLM provider is genuinely down, _run_turn
must phrase that as "I'll have someone follow up," not a generic error
(see docs/adr/0015). Uses the REAL database and the REAL Gateway's own
fallback-exhaustion logic (a provider that always fails, not a hand-wavy
mock of the exception type) — only the LLM provider itself is fake.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.api.ws.call import _run_turn
from dispatch.db.models import Customer, Property, Tenant
from dispatch.db.tenant import tenant_session
from dispatch.llm.gateway import Gateway
from dispatch.llm.router import ModelTier, Router, TaskType
from dispatch.llm.types import ProviderUnavailableError
from dispatch.rag.embeddings import EmbeddingProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class _AlwaysDownProvider:
    name = "always-down"

    async def generate_structured(self, **_kwargs: object) -> object:
        raise ProviderUnavailableError(self.name, "simulated total outage")

    async def generate_stream(self, **_kwargs: object) -> Any:
        raise ProviderUnavailableError(self.name, "simulated total outage")
        yield  # pragma: no cover - makes this an async generator function


class _FakeEmbedder:
    """diagnose's embedding call also needs to look like it's "down" for
    this test to reach the all-providers-exhausted path reliably and
    cheaply, without a real network call.
    """

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        raise ProviderUnavailableError("always-down", "simulated total outage")


def _all_task_types_router() -> Router:
    return Router(
        task_tiers={task_type: ModelTier.FAST for task_type in TaskType},
        provider_models={"always-down": {ModelTier.FAST: "fake-model"}},
    )


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)


@pytest_asyncio.fixture
async def seeded_property(session_factory: async_sessionmaker[AsyncSession]):
    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"Graceful Degradation Test Tenant {uuid.uuid4()}")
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

    try:
        yield tenant_id, property_id
    finally:
        async with tenant_session(session_factory, tenant_id) as session:
            params = {"id": str(tenant_id)}
            await session.execute(text("DELETE FROM jobs WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM properties WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM customers WHERE tenant_id = :id"), params)
        async with session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)}
            )


async def test_a_total_provider_outage_gets_a_specific_graceful_message(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_property: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_id, property_id = seeded_property
    gateway = Gateway([_AlwaysDownProvider()], _all_task_types_router())
    embedder: EmbeddingProvider = _FakeEmbedder()  # type: ignore[assignment]
    ws = _FakeWebSocket()

    await _run_turn(
        ws,
        session_factory,
        gateway,
        embedder,
        call_id=uuid.uuid4(),
        tenant_id=tenant_id,
        property_id=property_id,
        is_emergency=False,
        transcript_text="my furnace is broken",
        turn_id="turn-outage",
    )

    error_messages = [m for m in ws.sent if m["type"] == "error"]
    assert len(error_messages) == 1
    assert "follow up" in error_messages[0]["message"]
    assert "Something went wrong" not in error_messages[0]["message"]
