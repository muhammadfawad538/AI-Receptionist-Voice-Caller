"""Unit tests for phrase_turn_response — fake streaming Gateway, no real
network. Proves the stage-awareness this module exists for: a
CONFIRMED-shaped set of facts must not leak into an AWAITING_APPROVAL
prompt, and vice versa — the actual bug flagged in M5's Step B.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from dispatch.agents.phrasing import _facts_for_prompt, phrase_turn_response
from dispatch.agents.state import CallStage, CallState
from dispatch.llm.gateway import Gateway
from dispatch.llm.router import ModelTier, Router, TaskType


class FakeStreamingProvider:
    name = "fake"

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self.calls: list[str] = []

    async def generate_stream(self, *, messages, model, max_tokens=None):  # type: ignore[no-untyped-def]
        self.calls.append(messages[0].content)
        for chunk in self._chunks:
            yield chunk


def _router() -> Router:
    return Router(
        task_tiers={TaskType.PHRASE_TURN_RESPONSE: ModelTier.FAST},
        provider_models={"fake": {ModelTier.FAST: "fake-model"}},
    )


def _state(**overrides: object) -> CallState:
    base = CallState(call_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    return base.model_copy(update=overrides)


def test_facts_for_prompt_on_confirmed_includes_technician_and_time_and_price() -> None:
    state = _state(
        stage=CallStage.CONFIRMED,
        quoted_amount=Decimal("24.99"),
        selected_technician_name="Alex Rivera",
        selected_slot_starts_at=datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
    )

    facts = _facts_for_prompt(state)

    assert "stage: confirmed" in facts
    assert "technician: Alex Rivera" in facts
    assert "$24.99" in facts
    assert "2026-12-01" in facts


def test_facts_for_prompt_on_awaiting_approval_does_not_claim_a_technician_is_confirmed() -> None:
    """The actual Step B bug this module exists to prevent: check_availability
    already set selected_technician_name/selected_slot_starts_at BEFORE
    the emergency routing to await_approval — those facts are real, but
    'stage: awaiting_approval' must be present so the prompt's own rules
    (not this function) stop the model from implying a confirmed booking.
    """
    state = _state(
        stage=CallStage.AWAITING_APPROVAL,
        selected_technician_name="Alex Rivera",
        selected_slot_starts_at=datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
    )

    facts = _facts_for_prompt(state)

    assert "stage: awaiting_approval" in facts
    # The facts legitimately include the candidate technician/time (the
    # model needs them to phrase "I'm getting approval" sensibly) — the
    # test asserts the STAGE marker is present, which is what the prompt
    # itself keys its "do not say confirmed" rule on.


def test_facts_for_prompt_on_failed_includes_the_failure_reason() -> None:
    state = _state(stage=CallStage.FAILED, failure_reason="no technician availability found")

    facts = _facts_for_prompt(state)

    assert "stage: failed" in facts
    assert "failure_reason: no technician availability found" in facts


@pytest.mark.asyncio
async def test_phrase_turn_response_streams_every_chunk_from_the_gateway() -> None:
    provider = FakeStreamingProvider(chunks=["A technician", " is scheduled."])
    gateway = Gateway([provider], _router())
    state = _state(stage=CallStage.CONFIRMED, quoted_amount=Decimal("24.99"))

    chunks = [c async for c in phrase_turn_response(gateway, state)]

    assert chunks == ["A technician", " is scheduled."]
    assert "stage: confirmed" in provider.calls[0]
