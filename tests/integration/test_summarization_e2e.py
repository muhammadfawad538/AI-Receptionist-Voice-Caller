"""T3's real-stack proof: the one guarantee that matters most in
docs/adr/0014 — a safety-relevant statement made earlier in a long call
must survive VERBATIM in a real LLM-generated summary, not get
paraphrased or dropped to save space. Every other M6 test uses a fake
gateway to isolate the threshold logic (test_summarization.py); this is
the one place proving the real model actually honors that instruction.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.agents.state import CallState
from dispatch.config import get_settings
from dispatch.db.models import Call, Tenant
from dispatch.db.tenant import tenant_session
from dispatch.llm.factory import build_gateway
from dispatch.memory.summarization import build_call_context
from dispatch.memory.turns import AGENT_ROLE, CALLER_ROLE, record_call_turn

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_SAFETY_STATEMENT = "I smell gas near the furnace and it is getting stronger"


@pytest.fixture(scope="session", autouse=True)
def _require_full_stack() -> None:
    settings = get_settings()
    if settings.groq_api_key is None and settings.gemini_fast_model is None:
        pytest.skip("No LLM provider configured for the Gateway")


@pytest_asyncio.fixture
async def seeded_call(session_factory: async_sessionmaker[AsyncSession]):
    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"M6 Summarization E2E Test Tenant {uuid.uuid4()}")
        session.add(tenant)
        await session.flush()
        tenant_id = tenant.id

    async with tenant_session(session_factory, tenant_id) as session:
        call = Call(tenant_id=tenant_id)
        session.add(call)
        await session.flush()
        call_id = call.id

        # A long, padded transcript that comfortably crosses the real
        # summarization threshold, with the safety statement placed
        # EARLY — well within the portion that gets summarized away,
        # not the few most-recent turns kept verbatim regardless.
        filler = (
            "The caller described routine maintenance questions about their "
            "HVAC system in some detail, discussing filter schedules. "
        ) * 20
        turn_index = 0
        await record_call_turn(
            session,
            tenant_id=tenant_id,
            call_id=call_id,
            turn_index=turn_index,
            role=CALLER_ROLE,
            content=_SAFETY_STATEMENT,
        )
        turn_index += 1
        for _ in range(8):
            role = CALLER_ROLE if turn_index % 2 == 0 else AGENT_ROLE
            await record_call_turn(
                session,
                tenant_id=tenant_id,
                call_id=call_id,
                turn_index=turn_index,
                role=role,
                content=filler,
            )
            turn_index += 1

    try:
        yield tenant_id, call_id
    finally:
        async with tenant_session(session_factory, tenant_id) as session:
            params = {"id": str(tenant_id)}
            await session.execute(text("DELETE FROM call_turns WHERE tenant_id = :id"), params)
            await session.execute(text("DELETE FROM calls WHERE tenant_id = :id"), params)
        async with session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)}
            )


async def test_a_real_summary_preserves_a_safety_statement_verbatim(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_call: tuple[uuid.UUID, uuid.UUID],
) -> None:
    tenant_id, call_id = seeded_call
    settings = get_settings()
    gateway = build_gateway(settings)
    state = CallState(call_id=call_id, tenant_id=tenant_id)

    async with tenant_session(session_factory, tenant_id) as session:
        context = await build_call_context(session, gateway, state)

    assert "Summary of earlier parts of this call" in context, (
        "the transcript should have been long enough to actually trigger summarization"
    )
    assert _SAFETY_STATEMENT in context
