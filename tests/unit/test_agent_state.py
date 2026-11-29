"""Unit tests for CallState's three independent step caps — the actual
enforcement mechanism from docs/adr/0010. No LLM, no DB: this is exactly
the kind of agent-graph logic that must be testable on its own.
"""

from __future__ import annotations

import uuid

import pytest

from dispatch.agents.state import (
    MAX_LLM_CALLS,
    MAX_NODE_VISITS,
    MAX_SIDE_EFFECTING_CALLS,
    CallState,
    StepCapExceededError,
)


def _state() -> CallState:
    return CallState(call_id=uuid.uuid4(), tenant_id=uuid.uuid4())


def test_node_visits_cap_is_independent_of_the_other_two_counters() -> None:
    """A node that visits a lot but never calls an LLM or does a side
    effect must still trip its own cap — proves the three counters are
    genuinely separate, not one shared budget split three ways.
    """
    state = _state()
    for _ in range(MAX_NODE_VISITS):
        state.record_node_visit()

    with pytest.raises(StepCapExceededError) as exc_info:
        state.record_node_visit()

    assert exc_info.value.counter_name == "node_visits"
    assert state.steps.llm_calls == 0
    assert state.steps.side_effecting_calls == 0


def test_llm_call_cap_trips_independently() -> None:
    state = _state()
    for _ in range(MAX_LLM_CALLS):
        state.record_llm_call()

    with pytest.raises(StepCapExceededError) as exc_info:
        state.record_llm_call()

    assert exc_info.value.counter_name == "llm_calls"


def test_side_effecting_call_cap_trips_independently() -> None:
    """This is the cap that matters most: it bounds how many real-world
    actions (bookings, approval requests) one call can trigger, which a
    chatty-but-harmless agent would never come close to tripping on its
    own node-visit or LLM-call counts.
    """
    state = _state()
    for _ in range(MAX_SIDE_EFFECTING_CALLS):
        state.record_side_effecting_call()

    with pytest.raises(StepCapExceededError) as exc_info:
        state.record_side_effecting_call()

    assert exc_info.value.counter_name == "side_effecting_calls"


def test_a_chatty_but_harmless_loop_trips_the_llm_cap_without_tripping_the_side_effect_cap() -> (
    None
):
    """The scenario the three-way split exists for: a model that keeps
    re-diagnosing/re-quoting without ever booking anything blows past the
    LLM-call budget long before it would trip a side-effect cap, so a
    side-effect-only cap alone would have let this loop run unbounded.
    """
    state = _state()
    for _ in range(MAX_LLM_CALLS):
        state.record_llm_call()

    with pytest.raises(StepCapExceededError):
        state.record_llm_call()

    assert state.steps.side_effecting_calls == 0
