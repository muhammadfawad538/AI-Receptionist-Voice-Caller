"""Actually writing `call_turns` — the table M1 built specifically to
hold each utterance of a call, which M4/M5 never wrote to (see
docs/adr/0014). One row per caller utterance, one row per the agent's
full spoken response.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import CallTurn

CALLER_ROLE = "caller"
AGENT_ROLE = "agent"


async def record_call_turn(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    call_id: uuid.UUID,
    turn_index: int,
    role: str,
    content: str,
) -> None:
    """Idempotent by construction, not by a retry check: `call_turns` has
    `UniqueConstraint(call_id, turn_index)` (M1) — a genuine duplicate
    write at the same index fails loudly at the DB level rather than
    silently creating two rows for one utterance.
    """
    session.add(
        CallTurn(
            tenant_id=tenant_id,
            call_id=call_id,
            turn_index=turn_index,
            role=role,
            content=content,
        )
    )
    await session.flush()
