"""Unit tests for the call graph's routing functions — the actual proof
of docs/adr/0010's claim: "call flow is unit-testable independent of the
LLM." Every test here constructs a bare `CallState` by hand and asserts
where the graph would route it. No LLM, no DB, no LangGraph runtime.
"""

from __future__ import annotations

import uuid

from langgraph.graph import END

from dispatch.agents.graph import (
    _route_after_approval,
    _route_after_availability,
    _route_after_diagnose,
    _route_after_greet,
    _route_after_intake,
    _route_from_start,
    _route_to_end_if_failed,
)
from dispatch.agents.state import CallStage, CallState


def _state(**overrides: object) -> CallState:
    base = CallState(call_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    return base.model_copy(update=overrides)


def test_route_from_start_resumes_at_the_stage_a_call_was_left_at() -> None:
    """This is the actual resume mechanism — a call re-hydrated from
    `calls.state_snapshot` after a human took four minutes to approve
    must route straight back to where it was, not restart from greet.
    """
    for stage, expected_node in [
        (CallStage.GREETING, "greet"),
        (CallStage.INTAKE, "intake"),
        (CallStage.DIAGNOSING, "diagnose"),
        (CallStage.QUOTING, "quote"),
        (CallStage.CHECKING_AVAILABILITY, "check_availability"),
        (CallStage.AWAITING_APPROVAL, "await_approval"),
        (CallStage.BOOKING, "book"),
    ]:
        assert _route_from_start(_state(stage=stage)) == expected_node


def test_route_from_start_ends_immediately_for_a_finished_call() -> None:
    assert _route_from_start(_state(stage=CallStage.CONFIRMED)) == END
    assert _route_from_start(_state(stage=CallStage.FAILED)) == END
    assert _route_from_start(_state(stage=CallStage.ANSWERED)) == END


def test_route_after_greet_sends_emergencies_straight_to_diagnose() -> None:
    """The fast-track guarantee intake must never regress (docs/adr/0022,
    M9 Step B Q3) — `greet` itself decides the stage; this just proves
    the routing function reads that decision correctly.
    """
    assert _route_after_greet(_state(stage=CallStage.DIAGNOSING)) == "diagnose"
    assert _route_after_greet(_state(stage=CallStage.INTAKE)) == "intake"


def test_route_after_intake_waits_when_still_gathering() -> None:
    assert _route_after_intake(_state(stage=CallStage.INTAKE)) == END


def test_route_after_intake_sends_discovery_calls_straight_to_availability() -> None:
    """No diagnose, no quote for a free discovery-call booking (docs/adr/0022)."""
    assert (
        _route_after_intake(_state(stage=CallStage.CHECKING_AVAILABILITY)) == "check_availability"
    )


def test_route_after_intake_sends_everything_else_to_diagnose() -> None:
    assert _route_after_intake(_state(stage=CallStage.DIAGNOSING)) == "diagnose"


def test_route_after_diagnose_ends_on_answered_with_no_quote_or_booking() -> None:
    """A general inquiry gets answered and the call is done — it must
    never fall through to quoting or booking (docs/adr/0022).
    """
    assert _route_after_diagnose(_state(stage=CallStage.ANSWERED)) == END


def test_route_after_diagnose_ends_on_failure() -> None:
    assert _route_after_diagnose(_state(stage=CallStage.FAILED)) == END


def test_route_after_diagnose_continues_to_quote_otherwise() -> None:
    assert _route_after_diagnose(_state(stage=CallStage.QUOTING)) == "quote"


def test_route_to_end_if_failed_distinguishes_failure_from_progress() -> None:
    assert _route_to_end_if_failed(_state(stage=CallStage.FAILED)) == END
    assert _route_to_end_if_failed(_state(stage=CallStage.QUOTING)) == "continue"


def test_route_after_availability_sends_an_emergency_to_approval_not_straight_to_booking() -> None:
    """The actual HITL gate from docs/adr/0010 — this is the one routing
    decision that matters most in the whole graph.
    """
    emergency = _state(stage=CallStage.CHECKING_AVAILABILITY, is_emergency=True)
    routine = _state(stage=CallStage.CHECKING_AVAILABILITY, is_emergency=False)

    assert _route_after_availability(emergency) == "await_approval"
    assert _route_after_availability(routine) == "book"


def test_route_after_availability_ends_on_failure_regardless_of_emergency_flag() -> None:
    failed_emergency = _state(stage=CallStage.FAILED, is_emergency=True)
    assert _route_after_availability(failed_emergency) == END


def test_route_after_approval_only_proceeds_once_a_human_has_actually_approved() -> None:
    """A pending or just-created approval request must NOT advance to
    booking — only a human-recorded "approved" decision (reflected by
    await_approval setting stage=BOOKING) does.
    """
    approved = _state(stage=CallStage.BOOKING)
    still_pending = _state(stage=CallStage.AWAITING_APPROVAL)
    rejected = _state(stage=CallStage.FAILED)

    assert _route_after_approval(approved) == "book"
    assert _route_after_approval(still_pending) == END
    assert _route_after_approval(rejected) == END
