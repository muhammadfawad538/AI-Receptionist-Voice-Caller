"""Rolling summarization: bounds how much of a call's transcript gets
fed into a future LLM prompt as it grows, by condensing OLDER turns into
one compact note once the accumulated length crosses a real token
estimate — not a turn count (see docs/adr/0014 and the M6 learning-log:
a flat turn-count rule conflates "how many exchanges happened" with
"how much text that actually is").

Incremental, not from-scratch (found in M6's own staff review): once a
call crosses the threshold, every later turn would otherwise re-summarize
the entire, ever-growing older portion again — real, repeated LLM cost
for work that mostly hasn't changed since the last turn. `CallState`
carries the cache (`summary_so_far`/`summarized_up_to_turn_index`); only
turns strictly after that boundary are ever folded in.
"""

from __future__ import annotations

import tiktoken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.agents.state import CallState
from dispatch.db.models import CallTurn
from dispatch.guardrails.injection import wrap_untrusted
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role
from dispatch.memory.schemas import CallSummary

_ENCODING = tiktoken.get_encoding("cl100k_base")
_registry = PromptRegistry()

# Past this many estimated tokens of accumulated transcript, summarize
# the OLDER portion rather than keep including everything verbatim.
# Generous for this product's typical call length — most calls never
# cross it, which is the point: summarization runs only when actually
# needed, not preemptively on every call.
_SUMMARIZE_THRESHOLD_TOKENS = 1500
# The most recent turns always stay verbatim regardless of total length
# — the immediate exchange is what a new prompt most needs intact.
_KEEP_RECENT_TURNS = 4


def _count_tokens(text: str) -> int:
    return len(_ENCODING.encode(text))


def _format_turns(turns: list[CallTurn]) -> str:
    return "\n".join(f"{t.role}: {t.content}" for t in turns)


async def _summarize_turns(
    gateway: Gateway, turns: list[CallTurn], *, previous_summary: str | None
) -> str:
    prompt = _registry.get("summarize_call_history", version=3).render(
        previous_summary=wrap_untrusted(
            "Summary so far",
            previous_summary or "(none yet — this is the first summary for this call)",
        ),
        transcript=wrap_untrusted("New turns to incorporate", _format_turns(turns)),
    )
    result = await gateway.generate_structured(
        task_type=TaskType.SUMMARIZE_CALL_HISTORY,
        messages=[Message(role=Role.USER, content=prompt)],
        response_model=CallSummary,
    )
    return result.data.summary


async def build_call_context(session: AsyncSession, gateway: Gateway, state: CallState) -> str:
    """A prompt-ready block covering the WHOLE call so far: a summary of
    older turns — only (re)computed if NEW turns have aged past the
    cached boundary since last time — plus the most recent turns
    verbatim. Mutates `state.summary_so_far`/`summarized_up_to_turn_index`
    in place; the caller is responsible for persisting `state` afterward
    (same convention as every graph node — this module isn't a
    transaction boundary either).
    """
    turns = list(
        (
            await session.execute(
                select(CallTurn)
                .where(CallTurn.tenant_id == state.tenant_id, CallTurn.call_id == state.call_id)
                .order_by(CallTurn.turn_index)
            )
        )
        .scalars()
        .all()
    )

    if not turns:
        return "(no prior turns in this call)"

    total_tokens = sum(_count_tokens(t.content) for t in turns)
    if total_tokens <= _SUMMARIZE_THRESHOLD_TOKENS or len(turns) <= _KEEP_RECENT_TURNS:
        return _format_turns(turns)

    older_turns, recent_turns = turns[:-_KEEP_RECENT_TURNS], turns[-_KEEP_RECENT_TURNS:]

    already_covered = state.summarized_up_to_turn_index
    newly_aged_turns = [
        t for t in older_turns if already_covered is None or t.turn_index > already_covered
    ]

    if newly_aged_turns:
        state.summary_so_far = await _summarize_turns(
            gateway, newly_aged_turns, previous_summary=state.summary_so_far
        )
        state.summarized_up_to_turn_index = older_turns[-1].turn_index

    return (
        f"Summary of earlier parts of this call:\n{state.summary_so_far}\n\n"
        f"Most recent turns:\n{_format_turns(recent_turns)}"
    )
