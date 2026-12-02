"""Turns a finished turn's `CallState` into something actually speakable —
pure phrasing over already-decided facts, the same "LLM never makes an
unvalidated decision" principle as M3's citation-grounded answers.

By the time ANY `ainvoke()` call returns, `state.stage` is always exactly
one of CONFIRMED, AWAITING_APPROVAL, FAILED, ANSWERED, or INTAKE — every
other stage is mid-flow and the graph keeps going past it within the same
invocation (see `agents/graph.py`'s own routing). ANSWERED and INTAKE were
added in docs/adr/0022; the prompt is written around all five outcomes,
not the full `CallStage` enum.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from dispatch.agents.state import CallState
from dispatch.guardrails.injection import wrap_untrusted
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role

_registry = PromptRegistry()


def _facts_for_prompt(state: CallState) -> str:
    # Most of these facts are internally derived (stage, amounts, the
    # selected technician/time) — only diagnosis_summary ultimately
    # traces back to caller/document content, so only that one line
    # gets wrapped, not the whole block (docs/adr/0015).
    lines = [f"stage: {state.stage.value}"]
    if state.pending_follow_up_question:
        # Only ever set while stage is INTAKE — the one fact that
        # originates from the LLM's own generated text, not just
        # structured data, so it gets the same wrapping as diagnosis.
        lines.append(wrap_untrusted("follow_up_question", state.pending_follow_up_question))
    if state.diagnosis_summary:
        lines.append(wrap_untrusted("diagnosis", state.diagnosis_summary))
    if state.quoted_amount is not None:
        lines.append(f"quoted_amount: ${state.quoted_amount}")
    if state.selected_technician_name:
        lines.append(f"technician: {state.selected_technician_name}")
    if state.selected_slot_starts_at is not None:
        lines.append(f"scheduled_time: {state.selected_slot_starts_at.isoformat()}")
    if state.failure_reason:
        lines.append(f"failure_reason: {state.failure_reason}")
    return "\n".join(lines)


_NO_PRIOR_TURNS = "(this is the first exchange of the call)"


def phrase_turn_response(
    gateway: Gateway, state: CallState, *, prior_turns_context: str | None = None
) -> AsyncIterator[str]:
    """Streams the spoken-language response text, delta by delta — the
    caller (the WebSocket handler, T4) hands this straight to
    `chunk_into_sentences` (T2).

    `prior_turns_context` (M6, docs/adr/0014) is `memory.summarization`'s
    `build_call_context` output — most relevant for a call that's had
    several invocations already (e.g. repeated turns during a long
    approval wait), so the agent doesn't repeat itself identically or
    sound like it has no memory of what was just said moments ago.
    """
    prompt = _registry.get("phrase_turn_response", version=5).render(
        facts=_facts_for_prompt(state),
        prior_turns=wrap_untrusted(
            "Earlier turns in this call", prior_turns_context or _NO_PRIOR_TURNS
        ),
    )
    return gateway.generate_stream(
        task_type=TaskType.PHRASE_TURN_RESPONSE,
        messages=[Message(role=Role.USER, content=prompt)],
    )
