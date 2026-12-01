"""Strict Pydantic contracts for every agent tool's input and output.

This is the bouncer from docs/adr/0010: the LLM proposes arguments, but it
fills out a form — it never gets to touch SQL or an HTTP call directly.
Every *Request model requires `tenant_id` explicitly (never inferred from
ambient context) so a tool's own validation has something concrete to
check the caller's state against, and every side-effecting request takes
an `idempotency_key` for the same reason M1's `Booking.idempotency_key`
unique constraint exists: an LLM or network retry must not become a
duplicate real-world action.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class ToolError(Exception):
    """Base class for every tool-level failure that is a normal, expected
    outcome (not found, already booked, not authorized) — distinct from a
    bug, so callers can show the caller/operator a clear reason instead of
    a stack trace.
    """


class QuoteRequest(BaseModel):
    tenant_id: uuid.UUID
    sku: str = Field(min_length=1)


class QuoteResult(BaseModel):
    sku: str
    description: str
    unit_price: Decimal


class SkuNotFoundError(ToolError):
    def __init__(self, sku: str) -> None:
        self.sku = sku
        super().__init__(f"no price book item found for sku {sku!r}")


class CheckAvailabilityRequest(BaseModel):
    tenant_id: uuid.UUID
    required_skill: str | None = None
    earliest: datetime
    latest: datetime | None = None
    limit: int = Field(default=5, ge=1, le=20)


class AvailableSlot(BaseModel):
    slot_id: uuid.UUID
    technician_id: uuid.UUID
    technician_name: str
    starts_at: datetime
    ends_at: datetime


class CheckAvailabilityResult(BaseModel):
    slots: list[AvailableSlot]


class BookingRequest(BaseModel):
    tenant_id: uuid.UUID
    job_id: uuid.UUID
    technician_id: uuid.UUID
    slot_id: uuid.UUID
    idempotency_key: str = Field(min_length=1)


class BookingResult(BaseModel):
    booking_id: uuid.UUID
    status: str
    # True only the first time this idempotency_key actually created a row
    # — lets a caller tell "this just happened" from "this already
    # happened, here's what we found" without a second query.
    was_newly_created: bool


class SlotAlreadyBookedError(ToolError):
    def __init__(self, slot_id: uuid.UUID) -> None:
        self.slot_id = slot_id
        super().__init__(f"slot {slot_id} is already booked")


class RequestApprovalRequest(BaseModel):
    tenant_id: uuid.UUID
    job_id: uuid.UUID
    kind: str = Field(min_length=1)  # "emergency_dispatch" | "discount" | ...
    payload: dict[str, object]


class RequestApprovalResult(BaseModel):
    approval_id: uuid.UUID
    status: str


class ApprovalDecision(BaseModel):
    approval_id: uuid.UUID
    status: str  # "pending" | "approved" | "rejected"
    decided_by_user_id: uuid.UUID | None
    decided_at: datetime | None


class ApprovalNotFoundError(ToolError):
    def __init__(self, approval_id: uuid.UUID) -> None:
        self.approval_id = approval_id
        super().__init__(f"no approval found with id {approval_id}")


class PendingApproval(BaseModel):
    """One row of the operator dashboard's approval queue (M9) — the
    `Job` context (`diagnosis_summary`/`quoted_amount`) joined in so an
    operator isn't deciding "approve this $2,000 charge" blind.
    """

    approval_id: uuid.UUID
    job_id: uuid.UUID
    kind: str
    payload: dict[str, object]
    created_at: datetime
    diagnosis_summary: str | None
    quoted_amount: Decimal | None


class DecideApprovalRequest(BaseModel):
    """`decided_by_user_id` is deliberately required here, not optional or
    inferred — see `tools/approval.py`'s `decide_approval`. It must come
    from a verified operator session (M9, docs/adr/0017), never from a
    request body the caller controls.
    """

    tenant_id: uuid.UUID
    approval_id: uuid.UUID
    decision: Literal["approved", "rejected"]
    decided_by_user_id: uuid.UUID


class ApprovalAlreadyDecidedError(ToolError):
    """The double-decision race (M9 Step B, Q1): a second decision on an
    approval that's no longer pending. Distinct from `ApprovalNotFoundError`
    — this approval exists, it's just not decidable anymore.
    """

    def __init__(self, approval_id: uuid.UUID, status: str) -> None:
        self.approval_id = approval_id
        self.status = status
        super().__init__(f"approval {approval_id} was already decided (status={status})")
