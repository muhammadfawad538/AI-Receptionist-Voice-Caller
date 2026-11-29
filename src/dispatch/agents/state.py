"""The one object every node in M4's call graph reads and writes.

Three separate counters, not one "step count" — see docs/adr/0010 and the
M4 learning-log entry: a single shared cap lets at least one dangerous
pattern slip through uncapped (a chatty-but-harmless loop blows past an
LLM-call cap while making zero side effects; a side-effect-only cap says
nothing about how deep the graph's own traversal went). Each counter gets
its own independent limit, checked at the top of whichever node just did
that kind of work.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

# Generous but real limits for a call that should resolve in a handful of
# steps — not round numbers picked for show. A normal call (greet,
# diagnose, quote, check availability, book, confirm) visits ~6 nodes,
# makes ~3 LLM calls (classify intent, diagnose, maybe one retry), and
# performs at most 1-2 side effects (one booking, occasionally one
# approval request). These caps leave headroom for a retry or two at each
# step without being so loose they stop meaning anything.
MAX_NODE_VISITS = 25
MAX_LLM_CALLS = 10
MAX_SIDE_EFFECTING_CALLS = 3


class StepCapExceededError(Exception):
    """Raised the instant any one of the three counters exceeds its cap —
    never let the graph take one more step past the limit, since the
    limit's whole purpose is bounding worst-case cost/risk, not just
    logging a warning after the fact.
    """

    def __init__(self, counter_name: str, limit: int) -> None:
        self.counter_name = counter_name
        self.limit = limit
        super().__init__(f"step cap exceeded: {counter_name} reached its limit of {limit}")


class CallStage(StrEnum):
    """Where this call currently is in the graph — drives both the graph's
    own conditional routing and what an operator dashboard would show for
    an in-flight call.
    """

    GREETING = "greeting"
    DIAGNOSING = "diagnosing"
    QUOTING = "quoting"
    CHECKING_AVAILABILITY = "checking_availability"
    AWAITING_APPROVAL = "awaiting_approval"
    BOOKING = "booking"
    CONFIRMED = "confirmed"
    FAILED = "failed"


class StepCounts(BaseModel):
    node_visits: int = 0
    llm_calls: int = 0
    side_effecting_calls: int = 0


class CallState(BaseModel):
    """Persisted verbatim (as JSON) to `calls.state_snapshot` after every
    node transition (see T2's migration) — this is what makes a call
    resumable by a different process than the one that was handling it
    when, say, a human approval took four minutes and the original
    WebSocket connection is long gone.
    """

    model_config = ConfigDict(frozen=False)

    call_id: uuid.UUID
    tenant_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    property_id: uuid.UUID | None = None

    # Inputs this graph takes as GIVEN rather than solving itself — the
    # same scope boundary M3 drew around "who is calling" (not its job to
    # resolve). `customer_question` stands in for the caller's turns,
    # which M5's real-time voice path hasn't been built yet to supply
    # turn-by-turn; `is_emergency` stands in for a future intent
    # classifier. M4 owns the GRAPH mechanics around these inputs (state
    # transitions, the HITL gate, idempotent side effects), not deciding
    # what they are.
    customer_question: str | None = None
    is_emergency: bool = False

    stage: CallStage = CallStage.GREETING
    # The actual transcript's cursor (M6, docs/adr/0014) — call_turns has
    # UniqueConstraint(call_id, turn_index), so the writer needs to know
    # the next free index; persisted here rather than re-derived with a
    # MAX(turn_index) query every turn.
    next_turn_index: int = 0
    # The rolling summary's own cache (M6 staff review, docs/adr/0014):
    # without this, build_call_context would re-summarize the entire
    # older portion of the transcript from scratch on every turn once
    # the length threshold is crossed — real, repeated LLM cost for work
    # that mostly hasn't changed since the last turn. `summarized_up_to_turn_index`
    # is the boundary the cached summary already covers; only turns
    # AFTER it ever need to be folded in.
    summary_so_far: str | None = None
    summarized_up_to_turn_index: int | None = None
    diagnosis_summary: str | None = None
    quoted_sku: str | None = None
    quoted_amount: Decimal | None = None
    job_id: uuid.UUID | None = None
    selected_slot_id: uuid.UUID | None = None
    selected_technician_id: uuid.UUID | None = None
    # Human-readable, set alongside the ids above specifically so M5's
    # turn-phrasing step can describe a confirmed booking without its own
    # DB lookup — phrasing stays a pure "describe these facts" step, not
    # another place that queries the database.
    selected_technician_name: str | None = None
    selected_slot_starts_at: datetime | None = None
    pending_approval_id: uuid.UUID | None = None
    booking_id: uuid.UUID | None = None
    failure_reason: str | None = None

    steps: StepCounts = Field(default_factory=StepCounts)

    def record_node_visit(self) -> None:
        self.steps.node_visits += 1
        if self.steps.node_visits > MAX_NODE_VISITS:
            raise StepCapExceededError("node_visits", MAX_NODE_VISITS)

    def record_llm_call(self) -> None:
        self.steps.llm_calls += 1
        if self.steps.llm_calls > MAX_LLM_CALLS:
            raise StepCapExceededError("llm_calls", MAX_LLM_CALLS)

    def record_side_effecting_call(self) -> None:
        self.steps.side_effecting_calls += 1
        if self.steps.side_effecting_calls > MAX_SIDE_EFFECTING_CALLS:
            raise StepCapExceededError("side_effecting_calls", MAX_SIDE_EFFECTING_CALLS)
