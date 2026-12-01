"""The human-in-the-loop gate: the one tool M4 exists to make
architecturally unavoidable for high-impact actions (emergency dispatch,
a steep discount).

The actual guarantee isn't "this module can't write a decision" (M9 adds
`decide_approval` below, because something has to) — it's that the AGENT
GRAPH's tool-calling surface never reaches it. `agents/nodes.py` imports
only `request_approval` (create a PENDING row) and `get_approval_decision`
(read-only poll); `decide_approval` is called from exactly one place,
`api/approvals.py`'s dashboard route, which requires a verified human
operator session (docs/adr/0017). The LLM is never handed a tool that
could decide its own approval, regardless of what it's prompted to do.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import Approval, Job
from dispatch.tools.schemas import (
    ApprovalAlreadyDecidedError,
    ApprovalDecision,
    ApprovalNotFoundError,
    DecideApprovalRequest,
    PendingApproval,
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


async def list_pending_approvals(
    session: AsyncSession, tenant_id: uuid.UUID
) -> list[PendingApproval]:
    """The operator dashboard's queue (M9). Joins `Job` so an operator sees
    what they're approving (the diagnosis and quoted amount), not just an
    opaque id.
    """
    stmt = (
        select(Approval, Job.diagnosis_summary, Job.quoted_amount)
        .join(Job, Job.id == Approval.job_id)
        .where(Approval.tenant_id == tenant_id, Approval.status == "pending")
        .order_by(Approval.created_at)
    )
    rows = (await session.execute(stmt)).all()
    return [
        PendingApproval(
            approval_id=approval.id,
            job_id=approval.job_id,
            kind=approval.kind,
            payload=approval.payload,
            created_at=approval.created_at,
            diagnosis_summary=diagnosis_summary,
            quoted_amount=quoted_amount,
        )
        for approval, diagnosis_summary, quoted_amount in rows
    ]


async def decide_approval(
    session: AsyncSession, request: DecideApprovalRequest
) -> ApprovalDecision:
    """The ONLY function in this codebase that can move an approval out of
    `pending` — called exclusively from `api/approvals.py`'s authenticated
    dashboard route. See the module docstring for why that's the actual
    guarantee, not this function's existence.

    The double-decision race (M9 Step B, Q1 — two tabs, or a double-click)
    is closed by one atomic conditional `UPDATE ... WHERE status =
    'pending'`, the same pattern `book_technician` uses for slot claims:
    only one concurrent transaction's WHERE clause can ever match a given
    row, so a second decision always affects zero rows instead of
    silently overwriting the first.
    """
    stmt = (
        update(Approval)
        .where(
            Approval.id == request.approval_id,
            Approval.tenant_id == request.tenant_id,
            Approval.status == "pending",
        )
        .values(
            status=request.decision,
            decided_by_user_id=request.decided_by_user_id,
            decided_at=func.now(),
        )
        .returning(Approval.id, Approval.status, Approval.decided_by_user_id, Approval.decided_at)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is not None:
        return ApprovalDecision(
            approval_id=row.id,
            status=row.status,
            decided_by_user_id=row.decided_by_user_id,
            decided_at=row.decided_at,
        )

    # Zero rows affected: either this approval never existed (wrong id, or
    # it belongs to a different tenant and RLS already hid it) or it was
    # already decided — by this same request losing a race, or by a
    # second operator. A plain read here is safe (it only shapes the error
    # message) specifically BECAUSE the UPDATE above already ran: nothing
    # about this read is used to decide whether to act.
    existing = await get_approval_decision(session, request.tenant_id, request.approval_id)
    raise ApprovalAlreadyDecidedError(request.approval_id, existing.status)
