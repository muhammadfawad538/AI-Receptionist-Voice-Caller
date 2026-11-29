"""Turns a finished turn's `CallState` into something actually speakable —
pure phrasing over already-decided facts, the same "LLM never makes an
unvalidated decision" principle as M3's citation-grounded answers.

By the time ANY `ainvoke()` call returns, `state.stage` is always exactly
one of CONFIRMED, AWAITING_APPROVAL, or FAILED — every other stage is
mid-flow and the graph keeps going past it within the same invocation
(see `agents/graph.py`'s own routing). The prompt is written around
exactly those three outcomes, not the full `CallStage` enum.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from dispatch.agents.state import CallState
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role

_registry = PromptRegistry()


def _facts_for_prompt(state: CallState) -> str:
    lines = [f"stage: {state.stage.value}"]
    if state.diagnosis_summary:
        lines.append(f"diagnosis: {state.diagnosis_summary}")
    if state.quoted_amount is not None:
        lines.append(f"quoted_amount: ${state.quoted_amount}")
    if state.selected_technician_name:
        lines.append(f"technician: {state.selected_technician_name}")
    if state.selected_slot_starts_at is not None:
        lines.append(f"scheduled_time: {state.selected_slot_starts_at.isoformat()}")
    if state.failure_reason:
        lines.append(f"failure_reason: {state.failure_reason}")
    return "\n".join(lines)


def phrase_turn_response(gateway: Gateway, state: CallState) -> AsyncIterator[str]:
    """Streams the spoken-language response text, delta by delta — the
    caller (the WebSocket handler, T4) hands this straight to
    `chunk_into_sentences` (T2).
    """
    prompt = _registry.get("phrase_turn_response", version=1).render(facts=_facts_for_prompt(state))
    return gateway.generate_stream(
        task_type=TaskType.PHRASE_TURN_RESPONSE,
        messages=[Message(role=Role.USER, content=prompt)],
    )
