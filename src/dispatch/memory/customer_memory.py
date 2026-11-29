"""Long-term, cross-call memory for a property — a plain, tenant-scoped
SQL query over a handful of structured rows (past jobs, equipment on
file), not semantic search. See docs/adr/0014 for why: this data's
actual size and shape don't need embeddings the way M3's knowledge base
does.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import Equipment, Job

_MAX_PAST_JOBS = 5
_MAX_EQUIPMENT_ITEMS = 10

_HEDGE = (
    "The following is on file for this property. It may be outdated — "
    "equipment gets replaced and jobs get done without this record always "
    "being updated. Weigh it against what the caller is describing right "
    "now; never treat it as settled fact over their own account."
)


async def load_property_memory(
    session: AsyncSession, tenant_id: uuid.UUID, property_id: uuid.UUID
) -> str | None:
    """Returns a concise, explicitly-hedged summary of what's on file for
    this property, or `None` if there's nothing (a first-time caller, or
    a property with no equipment/job history yet) — callers decide what
    "nothing on file" means for their prompt (see `rag.answer`'s
    `customer_context` parameter, which simply omits the block).
    """
    equipment_rows = (
        (
            await session.execute(
                select(Equipment)
                .where(Equipment.tenant_id == tenant_id, Equipment.property_id == property_id)
                .order_by(Equipment.created_at.desc())
                .limit(_MAX_EQUIPMENT_ITEMS)
            )
        )
        .scalars()
        .all()
    )

    job_rows = (
        (
            await session.execute(
                select(Job)
                .where(Job.tenant_id == tenant_id, Job.property_id == property_id)
                .order_by(Job.created_at.desc())
                .limit(_MAX_PAST_JOBS)
            )
        )
        .scalars()
        .all()
    )

    if not equipment_rows and not job_rows:
        return None

    lines = [_HEDGE]
    for item in equipment_rows:
        details = ", ".join(
            part
            for part in (
                item.manufacturer,
                item.model_number,
                f"installed {item.install_year}" if item.install_year else None,
            )
            if part
        )
        suffix = f" ({details})" if details else ""
        lines.append(f"- Equipment on file: {item.equipment_type}{suffix}")

    for job in job_rows:
        if job.diagnosis_summary:
            lines.append(
                f"- Past job ({job.created_at.date().isoformat()}, "
                f"status={job.status}): {job.diagnosis_summary}"
            )

    return "\n".join(lines)
