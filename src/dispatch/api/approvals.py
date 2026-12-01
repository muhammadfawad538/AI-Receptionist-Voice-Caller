"""The operator dashboard's approval queue and decision endpoints (M9).

This is the write path M4's `request_approval` tool deliberately left for
a human (see `tools/approval.py`'s module docstring). `decide` requires
BOTH a verified operator session and a matching CSRF token
(`require_csrf`, docs/adr/0017) — it's the one endpoint in this app that
can authorize spending someone's money, so it gets the strictest gate of
any route here.

`decision.decided_by_user_id` always comes from the verified session
(`operator.user_id`), never from the request body — a client could put
anything in a JSON body, but it can't forge another operator's session.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.api.auth.dependencies import get_current_operator, require_csrf
from dispatch.api.auth.security import SessionClaims
from dispatch.api.dependencies import get_session_factory
from dispatch.db.tenant import tenant_session
from dispatch.tools.approval import decide_approval, list_pending_approvals
from dispatch.tools.schemas import (
    ApprovalAlreadyDecidedError,
    ApprovalDecision,
    ApprovalNotFoundError,
    DecideApprovalRequest,
    PendingApproval,
)

router = APIRouter(prefix="/approvals", tags=["approvals"])


class DecisionBody(BaseModel):
    decision: Literal["approved", "rejected"]


@router.get("", response_model=list[PendingApproval])
async def list_approvals(
    operator: SessionClaims = Depends(get_current_operator),
    session_factory: async_sessionmaker[AsyncSession] | None = Depends(get_session_factory),
) -> list[PendingApproval]:
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is not configured.")

    async with tenant_session(session_factory, operator.tenant_id) as session:
        return await list_pending_approvals(session, operator.tenant_id)


@router.post("/{approval_id}/decide", response_model=ApprovalDecision)
async def decide(
    approval_id: uuid.UUID,
    body: DecisionBody,
    operator: SessionClaims = Depends(get_current_operator),
    # `require_csrf` returns None — it's a pure side-effect check, not an
    # identity source. FastAPI caches `get_current_operator` per request,
    # so this doesn't re-verify the cookie a second time; it just adds the
    # CSRF check on top of the same resolved identity `operator` already is.
    _csrf_checked: None = Depends(require_csrf),
    session_factory: async_sessionmaker[AsyncSession] | None = Depends(get_session_factory),
) -> ApprovalDecision:
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is not configured.")

    async with tenant_session(session_factory, operator.tenant_id) as session:
        try:
            return await decide_approval(
                session,
                DecideApprovalRequest(
                    tenant_id=operator.tenant_id,
                    approval_id=approval_id,
                    decision=body.decision,
                    decided_by_user_id=operator.user_id,
                ),
            )
        except ApprovalNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Approval not found.") from exc
        except ApprovalAlreadyDecidedError as exc:
            raise HTTPException(
                status_code=409, detail=f"Approval was already {exc.status}."
            ) from exc
