"""The call graph itself: wires `CallNodes`' methods together with
LangGraph, including the routing that makes a call RESUMABLE.

This project does not use LangGraph's own checkpointer (docs/adr/0010) —
instead, every invocation starts at `START` and a router (`_route_from_start`)
sends it directly to the node matching `state.stage`, which was loaded
back from `calls.state_snapshot`. A call paused at `await_approval` simply
has nothing more to do on THIS invocation (the conditional edge after it
routes to `END` while `status == "pending"`); a LATER invocation with the
same `CallState` (re-hydrated from the DB) resumes exactly there. This is
what makes "a human takes 4 minutes to approve, and the caller already
hung up" safe — see the M4 learning-log entry.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from langfuse import Langfuse
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.agents.nodes import CallNodes
from dispatch.agents.state import TERMINAL_STAGES, CallStage, CallState
from dispatch.llm.gateway import Gateway
from dispatch.observability.tracing import traced_span
from dispatch.rag.embeddings import EmbeddingProvider

_NodeFn = Callable[[CallState], Coroutine[Any, Any, CallState]]


def _traced(tracer: Langfuse | None, node_name: str, node_fn: _NodeFn) -> _NodeFn:
    """Wraps a node function in its own span (docs/adr/0016) — nests
    under the SAME trace as any LLM calls the node makes (the Gateway
    creates those), via OTel's own context propagation, giving the full
    per-call waterfall: which nodes ran, which LLM calls each one made,
    how long each took. Metadata only (call_id, stage) — never state
    content, same reasoning as the Gateway's own tracing.
    """

    async def wrapped(state: CallState) -> CallState:
        async with traced_span(
            tracer,
            f"node.{node_name}",
            as_type="span",
            metadata={"call_id": str(state.call_id), "stage": state.stage.value},
        ):
            return await node_fn(state)

    return wrapped


_STAGE_TO_NODE: dict[CallStage, str] = {
    CallStage.GREETING: "greet",
    CallStage.INTAKE: "intake",
    CallStage.DIAGNOSING: "diagnose",
    CallStage.QUOTING: "quote",
    CallStage.CHECKING_AVAILABILITY: "check_availability",
    CallStage.AWAITING_APPROVAL: "await_approval",
    CallStage.BOOKING: "book",
}


def _route_from_start(state: CallState) -> str:
    """Sends a fresh invocation to the node matching the call's CURRENT
    stage — the resume mechanism. Resuming an already-finished INQUIRY
    (`TERMINAL_STAGES`, docs/adr/0022) has nothing left to do for THIS
    state object specifically — re-invoking the exact same already-
    CONFIRMED/FAILED/ANSWERED state (a retry, a duplicate delivery) must
    stay a no-op, which is what every idempotent-resume test in
    test_agent_e2e.py relies on. A genuinely NEW caller utterance after
    an earlier inquiry resolved never reaches this router in that
    stale state at all — `api/ws/call.py`'s `_load_or_init_state`
    resets a terminal snapshot back to GREETING first, specifically so
    that case comes in here looking like any other fresh call.
    """
    if state.stage in TERMINAL_STAGES:
        return END
    return _STAGE_TO_NODE[state.stage]


def _route_after_greet(state: CallState) -> str:
    """`greet` already decided INTAKE vs DIAGNOSING (emergency fast-track,
    docs/adr/0022) — same lookup `_route_from_start` uses to resume.
    """
    return _STAGE_TO_NODE[state.stage]


def _route_after_intake(state: CallState) -> str:
    """Three outcomes, all already decided by the `intake` node itself:
    still gathering (stage unchanged, END — the next transcript resumes
    here), enough for a free discovery-call booking (straight to
    check_availability, no diagnose/quote), or enough for anything else
    (normal diagnose path).
    """
    if state.stage == CallStage.INTAKE:
        return END
    return _STAGE_TO_NODE.get(state.stage, END)


def _route_after_diagnose(state: CallState) -> str:
    """FAILED and ANSWERED (docs/adr/0022) both mean nothing more to do;
    anything else (QUOTING) continues to the quote node as before.
    """
    return END if state.stage in (CallStage.FAILED, CallStage.ANSWERED) else "quote"


def _route_after_availability(state: CallState) -> str:
    if state.stage == CallStage.FAILED:
        return END
    return "await_approval" if state.is_emergency else "book"


def _route_after_approval(state: CallState) -> str:
    """`await_approval` only advances `state.stage` to BOOKING once a
    human has actually approved — every other case (still pending,
    rejected, or just-created-the-request) means this invocation has
    nothing more to do right now.
    """
    return "book" if state.stage == CallStage.BOOKING else END


def _route_to_end_if_failed(state: CallState) -> str:
    return END if state.stage == CallStage.FAILED else "continue"


def build_call_graph(
    session: AsyncSession, gateway: Gateway, embedder: EmbeddingProvider
) -> CompiledStateGraph[CallState, Any, Any, Any]:
    nodes = CallNodes(session, gateway, embedder)
    tracer = gateway.tracer

    # Every add_node call below carries a mypy suppression: LangGraph's
    # overloaded stub resolves a bound method (CallNodes.greet etc.)
    # against its Runnable/_Node variants fine, but NOT a structurally
    # identical closure one level removed (_traced's `wrapped`) — a
    # mypy generic-inference quirk in a third-party stub, not a real
    # type error. Verified at runtime: the graph compiles and runs
    # identically either way (confirmed live before adding these).
    graph = StateGraph(CallState)
    graph.add_node("greet", _traced(tracer, "greet", nodes.greet))  # type: ignore[call-overload]
    graph.add_node("intake", _traced(tracer, "intake", nodes.intake))  # type: ignore[call-overload]
    graph.add_node("diagnose", _traced(tracer, "diagnose", nodes.diagnose))  # type: ignore[call-overload]
    graph.add_node("quote", _traced(tracer, "quote", nodes.quote))  # type: ignore[call-overload]
    graph.add_node(
        "check_availability", _traced(tracer, "check_availability", nodes.check_availability_node)
    )  # type: ignore[call-overload]
    graph.add_node("await_approval", _traced(tracer, "await_approval", nodes.await_approval))  # type: ignore[call-overload]
    graph.add_node("book", _traced(tracer, "book", nodes.book))  # type: ignore[call-overload]

    graph.add_conditional_edges(
        START,
        _route_from_start,
        {
            "greet": "greet",
            "intake": "intake",
            "diagnose": "diagnose",
            "quote": "quote",
            "check_availability": "check_availability",
            "await_approval": "await_approval",
            "book": "book",
            END: END,
        },
    )

    graph.add_conditional_edges(
        "greet", _route_after_greet, {"intake": "intake", "diagnose": "diagnose"}
    )
    graph.add_conditional_edges(
        "intake",
        _route_after_intake,
        {"diagnose": "diagnose", "check_availability": "check_availability", END: END},
    )
    graph.add_conditional_edges("diagnose", _route_after_diagnose, {"quote": "quote", END: END})
    graph.add_conditional_edges(
        "quote", _route_to_end_if_failed, {"continue": "check_availability", END: END}
    )
    graph.add_conditional_edges(
        "check_availability",
        _route_after_availability,
        {"await_approval": "await_approval", "book": "book", END: END},
    )
    graph.add_conditional_edges("await_approval", _route_after_approval, {"book": "book", END: END})
    graph.add_edge("book", END)

    return graph.compile()
