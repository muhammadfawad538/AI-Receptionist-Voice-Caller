"""Unit tests for the tool contract schemas — the one place that matters
for "the LLM fills out a form, the form has a bouncer" (docs/adr/0010).
Proves the schemas actually reject what they're supposed to reject.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from dispatch.tools.schemas import (
    BookingRequest,
    CheckAvailabilityRequest,
    QuoteRequest,
    RequestApprovalRequest,
)


def test_quote_request_rejects_an_empty_sku() -> None:
    with pytest.raises(ValidationError):
        QuoteRequest(tenant_id=uuid.uuid4(), sku="")


def test_booking_request_rejects_an_empty_idempotency_key() -> None:
    with pytest.raises(ValidationError):
        BookingRequest(
            tenant_id=uuid.uuid4(),
            job_id=uuid.uuid4(),
            technician_id=uuid.uuid4(),
            slot_id=uuid.uuid4(),
            idempotency_key="",
        )


def test_check_availability_request_rejects_limit_above_twenty() -> None:
    """A tool argument the LLM proposes is still an argument an LLM
    proposes — an absurd limit (e.g. hallucinated, or an attempt to pull
    an unreasonable amount of data) must fail validation, not quietly
    get clamped or passed straight to the database.
    """
    with pytest.raises(ValidationError):
        CheckAvailabilityRequest(tenant_id=uuid.uuid4(), earliest=datetime.now(UTC), limit=21)


def test_request_approval_requires_a_non_empty_kind() -> None:
    with pytest.raises(ValidationError):
        RequestApprovalRequest(tenant_id=uuid.uuid4(), job_id=uuid.uuid4(), kind="", payload={})


def test_valid_requests_construct_cleanly() -> None:
    QuoteRequest(tenant_id=uuid.uuid4(), sku="HVAC-FILTER-16x20")
    CheckAvailabilityRequest(tenant_id=uuid.uuid4(), earliest=datetime.now(UTC))
    BookingRequest(
        tenant_id=uuid.uuid4(),
        job_id=uuid.uuid4(),
        technician_id=uuid.uuid4(),
        slot_id=uuid.uuid4(),
        idempotency_key="call-123-turn-7-book",
    )
    RequestApprovalRequest(
        tenant_id=uuid.uuid4(),
        job_id=uuid.uuid4(),
        kind="emergency_dispatch",
        payload={"reason": "gas smell reported"},
    )
