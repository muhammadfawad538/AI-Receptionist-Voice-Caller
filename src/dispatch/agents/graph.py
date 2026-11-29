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

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.agents.nodes import CallNodes
from dispatch.agents.state import CallStage, CallState
from dispatch.llm.gateway import Gateway
from dispatch.rag.embeddings import EmbeddingProvider

_STAGE_TO_NODE: dict[CallStage, str] = {
    CallStage.GREETING: "greet",
    CallStage.DIAGNOSING: "diagnose",
    CallStage.QUOTING: "quote",
    CallStage.CHECKING_AVAILABILITY: "check_availability",
    CallStage.AWAITING_APPROVAL: "await_approval",
    CallStage.BOOKING: "book",
}


def _route_from_start(state: CallState) -> str:
    """Sends a fresh invocation to the node matching the call's CURRENT
    stage — the resume mechanism. `CONFIRMED`/`FAILED` are terminal: an
    invocation of an already-finished call has nothing left to do.
    """
    if state.stage in (CallStage.CONFIRMED, CallStage.FAILED):
        return END
    return _STAGE_TO_NODE[state.stage]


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

    graph = StateGraph(CallState)
    graph.add_node("greet", nodes.greet)
    graph.add_node("diagnose", nodes.diagnose)
    graph.add_node("quote", nodes.quote)
    graph.add_node("check_availability", nodes.check_availability_node)
    graph.add_node("await_approval", nodes.await_approval)
    graph.add_node("book", nodes.book)

    graph.add_conditional_edges(
        START,
        _route_from_start,
        {
            "greet": "greet",
            "diagnose": "diagnose",
            "quote": "quote",
            "check_availability": "check_availability",
            "await_approval": "await_approval",
            "book": "book",
            END: END,
        },
    )

    graph.add_edge("greet", "diagnose")
    graph.add_conditional_edges(
        "diagnose", _route_to_end_if_failed, {"continue": "quote", END: END}
    )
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
