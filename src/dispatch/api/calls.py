"""Read-only call history for the operator dashboard (M9).

Every `CallTurn.content` is already redacted/summarized at WRITE time (see
its model docstring, M7's guardrails) — this layer only has to enforce WHO
can see it (an authenticated operator, scoped to their own tenant), not
re-sanitize anything. No CSRF needed anywhere here: nothing in this file
changes state.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.api.auth.dependencies import get_current_operator
from dispatch.api.auth.security import SessionClaims
from dispatch.api.dependencies import get_session_factory
from dispatch.db.models import Call, CallTurn
from dispatch.db.tenant import tenant_session

router = APIRouter(prefix="/calls", tags=["calls"])


class CallSummary(BaseModel):
    call_id: uuid.UUID
    customer_id: uuid.UUID | None
    status: str
    created_at: datetime


class CallTurnOut(BaseModel):
    turn_index: int
    role: str
    content: str
    created_at: datetime


class CallDetail(CallSummary):
    turns: list[CallTurnOut]


@router.get("", response_model=list[CallSummary])
async def list_calls(
    operator: SessionClaims = Depends(get_current_operator),
    session_factory: async_sessionmaker[AsyncSession] | None = Depends(get_session_factory),
) -> list[CallSummary]:
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is not configured.")

    async with tenant_session(session_factory, operator.tenant_id) as session:
        stmt = (
            select(Call)
            .where(Call.tenant_id == operator.tenant_id)
            .order_by(Call.created_at.desc())
        )
        calls = (await session.execute(stmt)).scalars().all()

    return [
        CallSummary(
            call_id=call.id,
            customer_id=call.customer_id,
            status=call.status,
            created_at=call.created_at,
        )
        for call in calls
    ]


@router.get("/{call_id}", response_model=CallDetail)
async def get_call(
    call_id: uuid.UUID,
    operator: SessionClaims = Depends(get_current_operator),
    session_factory: async_sessionmaker[AsyncSession] | None = Depends(get_session_factory),
) -> CallDetail:
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is not configured.")

    async with tenant_session(session_factory, operator.tenant_id) as session:
        # `session.get` issues a real SELECT, still subject to RLS — a
        # call belonging to another tenant comes back None here, the same
        # honest 404 (not 403) the approvals routes use: RLS hides the
        # row rather than revealing it exists under a tenant this
        # operator can't touch.
        call = await session.get(Call, call_id)
        if call is None:
            raise HTTPException(status_code=404, detail="Call not found.")

        turns_stmt = (
            select(CallTurn).where(CallTurn.call_id == call_id).order_by(CallTurn.turn_index)
        )
        turns = (await session.execute(turns_stmt)).scalars().all()

    return CallDetail(
        call_id=call.id,
        customer_id=call.customer_id,
        status=call.status,
        created_at=call.created_at,
        turns=[
            CallTurnOut(
                turn_index=turn.turn_index,
                role=turn.role,
                content=turn.content,
                created_at=turn.created_at,
            )
            for turn in turns
        ],
    )
