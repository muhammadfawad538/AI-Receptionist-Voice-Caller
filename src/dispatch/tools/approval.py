"""The human-in-the-loop gate: the one tool M4 exists to make
architecturally unavoidable for high-impact actions (emergency dispatch,
a steep discount). `request_approval` only ever creates a PENDING row —
nothing in this module can mark an approval decided. That decision is
made by a human, through a separate path (the operator dashboard, M9),
writing directly to the `Approval` row's `status`/`decided_by_user_id`/
`decided_at` columns. Giving the agent graph no function call that could
decide its own approval is the actual guarantee, not a comment asking it
not to.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import Approval
from dispatch.tools.schemas import (
    ApprovalDecision,
    ApprovalNotFoundError,
    RequestApprovalRequest,
    RequestApprovalResult,
)


async def request_approval(
    session: AsyncSession, request: RequestApprovalRequest
) -> RequestApprovalResult:
    approval = Approval(
        tenant_id=request.tenant_id,
        job_id=request.job_id,
        kind=request.kind,
        payload=request.payload,
    )
    session.add(approval)
    await session.flush()
    return RequestApprovalResult(approval_id=approval.id, status=approval.status)


async def get_approval_decision(
    session: AsyncSession, tenant_id: uuid.UUID, approval_id: uuid.UUID
) -> ApprovalDecision:
    """Polled by the graph's `await_approval` node (T5) after each resume
    to check whether a human has acted yet. Read-only by construction —
    this module has no function that writes `status`, `decided_by_user_id`,
    or `decided_at`.
    """
    stmt = select(Approval).where(Approval.tenant_id == tenant_id, Approval.id == approval_id)
    approval = (await session.execute(stmt)).scalar_one_or_none()
    if approval is None:
        raise ApprovalNotFoundError(approval_id)

    return ApprovalDecision(
        approval_id=approval.id,
        status=approval.status,
        decided_by_user_id=approval.decided_by_user_id,
        decided_at=approval.decided_at,
    )
