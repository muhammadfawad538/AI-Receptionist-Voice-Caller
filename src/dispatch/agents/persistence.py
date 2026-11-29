"""The one write every node (and now M6's turn-recording) uses to keep
`calls.state_snapshot` in sync with the in-memory `CallState` — see
docs/adr/0010 for why this is OUR OWN schema, not LangGraph's checkpointer.
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.agents.state import CallState
from dispatch.db.models import Call


async def persist_call_state(session: AsyncSession, state: CallState) -> None:
    await session.execute(
        update(Call)
        .where(Call.id == state.call_id)
        .values(state_snapshot=state.model_dump(mode="json"))
    )
    await session.flush()
