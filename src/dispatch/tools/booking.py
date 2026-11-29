"""The booking tool: the one place in M4 that creates a real-world side
effect with money and a technician's schedule attached. Two distinct
races to defend against, not one:

1. The SAME logical request arriving twice (an LLM or network retry) —
   must produce the SAME booking, not two. Guarded by `Booking`'s own
   `UniqueConstraint("tenant_id", "idempotency_key")` (see models.py).
2. TWO DIFFERENT requests racing for the SAME slot — must result in
   exactly one winner. Guarded by an atomic conditional UPDATE on
   `AvailabilitySlot.is_booked`: only one concurrent transaction's
   `WHERE is_booked = false` can ever match a given row.

A `SAVEPOINT` (`session.begin_nested()`) scopes the claim+insert pair so a
failure here only undoes ITS OWN work, not whatever the caller already
did earlier in the same transaction — this module doesn't own the
transaction boundary (same convention as `rag.ingestion`), it just needs
its own internal atomicity.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import AvailabilitySlot, Booking
from dispatch.tools.schemas import BookingRequest, BookingResult, SlotAlreadyBookedError


async def _find_existing_booking(session: AsyncSession, request: BookingRequest) -> Booking | None:
    stmt = select(Booking).where(
        Booking.tenant_id == request.tenant_id,
        Booking.idempotency_key == request.idempotency_key,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def book_technician(session: AsyncSession, request: BookingRequest) -> BookingResult:
    """Raises `SlotAlreadyBookedError` if the slot lost the race to a
    DIFFERENT request. A retry of the SAME request (same idempotency_key)
    never raises it — see `_find_existing_booking`.
    """
    existing = await _find_existing_booking(session, request)
    if existing is not None:
        return BookingResult(
            booking_id=existing.id, status=existing.status, was_newly_created=False
        )

    try:
        async with session.begin_nested():
            claim = await session.execute(
                update(AvailabilitySlot)
                .where(
                    AvailabilitySlot.id == request.slot_id,
                    AvailabilitySlot.tenant_id == request.tenant_id,
                    AvailabilitySlot.is_booked.is_(False),
                )
                .values(is_booked=True)
                .returning(AvailabilitySlot.id)
            )
            if claim.scalar_one_or_none() is None:
                raise SlotAlreadyBookedError(request.slot_id)

            booking = Booking(
                tenant_id=request.tenant_id,
                job_id=request.job_id,
                technician_id=request.technician_id,
                slot_id=request.slot_id,
                idempotency_key=request.idempotency_key,
            )
            session.add(booking)
            await session.flush()
    except IntegrityError:
        # The one genuinely concurrent case: two requests carrying the
        # SAME idempotency_key both passed the SELECT above before either
        # committed. The unique constraint lets exactly one INSERT
        # through; this is the other one losing that race, not a new
        # failure — the correct response is the WINNER's booking, because
        # that's what "idempotent" actually means for a true tie.
        existing = await _find_existing_booking(session, request)
        if existing is None:
            raise
        return BookingResult(
            booking_id=existing.id, status=existing.status, was_newly_created=False
        )

    return BookingResult(booking_id=booking.id, status=booking.status, was_newly_created=True)
