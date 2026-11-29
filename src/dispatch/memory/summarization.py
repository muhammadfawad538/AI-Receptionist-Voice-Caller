"""Rolling summarization: bounds how much of a call's transcript gets
fed into a future LLM prompt as it grows, by condensing OLDER turns into
one compact note once the accumulated length crosses a real token
estimate — not a turn count (see docs/adr/0014 and the M6 learning-log:
a flat turn-count rule conflates "how many exchanges happened" with
"how much text that actually is").
"""

from __future__ import annotations

import uuid

import tiktoken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import CallTurn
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


async def _summarize_turns(gateway: Gateway, turns: list[CallTurn]) -> str:
    prompt = _registry.get("summarize_call_history", version=1).render(
        transcript=_format_turns(turns)
    )
    result = await gateway.generate_structured(
        task_type=TaskType.SUMMARIZE_CALL_HISTORY,
        messages=[Message(role=Role.USER, content=prompt)],
        response_model=CallSummary,
    )
    return result.data.summary


async def build_call_context(
    session: AsyncSession,
    gateway: Gateway,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
) -> str:
    """A prompt-ready block covering the WHOLE call so far: a summary of
    older turns — only generated if the transcript actually crossed the
    threshold — plus the most recent turns verbatim.
    """
    turns = (
        (
            await session.execute(
                select(CallTurn)
                .where(CallTurn.tenant_id == tenant_id, CallTurn.call_id == call_id)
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
        return _format_turns(list(turns))

    older_turns, recent_turns = list(turns[:-_KEEP_RECENT_TURNS]), list(turns[-_KEEP_RECENT_TURNS:])
    summary = await _summarize_turns(gateway, older_turns)
    return (
        f"Summary of earlier parts of this call:\n{summary}\n\n"
        f"Most recent turns:\n{_format_turns(recent_turns)}"
    )
