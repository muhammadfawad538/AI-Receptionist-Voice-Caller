"""The check-availability tool: finds open technician slots for the agent
to offer a caller. Read-only, same reasoning as quote.py.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import AvailabilitySlot, Technician
from dispatch.tools.schemas import AvailableSlot, CheckAvailabilityRequest, CheckAvailabilityResult


async def check_availability(
    session: AsyncSession, request: CheckAvailabilityRequest
) -> CheckAvailabilityResult:
    """Only active technicians, only unbooked slots, only slots starting
    at or after `earliest` (and at or before `latest` if given). When
    `required_skill` is set, only technicians whose `skills` JSONB list
    contains it — `.contains([...])` compiles to Postgres's `@>`
    containment operator, not a Python-side filter, so this stays a
    single indexed-by-tenant query rather than pulling every slot home
    to filter in the application.
    """
    stmt = (
        select(AvailabilitySlot, Technician)
        .join(Technician, AvailabilitySlot.technician_id == Technician.id)
        .where(
            AvailabilitySlot.tenant_id == request.tenant_id,
            AvailabilitySlot.is_booked.is_(False),
            Technician.is_active.is_(True),
            AvailabilitySlot.starts_at >= request.earliest,
        )
        .order_by(AvailabilitySlot.starts_at)
        .limit(request.limit)
    )
    if request.latest is not None:
        stmt = stmt.where(AvailabilitySlot.starts_at <= request.latest)
    if request.required_skill is not None:
        stmt = stmt.where(Technician.skills.contains([request.required_skill]))

    rows = (await session.execute(stmt)).all()

    return CheckAvailabilityResult(
        slots=[
            AvailableSlot(
                slot_id=slot.id,
                technician_id=technician.id,
                technician_name=technician.full_name,
                starts_at=slot.starts_at,
                ends_at=slot.ends_at,
            )
            for slot, technician in rows
        ]
    )
