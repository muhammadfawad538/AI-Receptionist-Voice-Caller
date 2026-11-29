"""The quote tool: looks up one price book item for the agent to quote a
caller. Read-only — no idempotency key needed (see docs/adr/0010 and the
M4 learning-log: idempotency protects side effects, not reads).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import PriceBookItem
from dispatch.tools.schemas import QuoteRequest, QuoteResult, SkuNotFoundError


async def list_price_book_items(session: AsyncSession, tenant_id: uuid.UUID) -> list[QuoteResult]:
    """All of a tenant's price book, tenant-scoped — the candidate list
    the quote node's LLM call picks from. Read-only, same reasoning as
    `get_quote`.
    """
    stmt = select(PriceBookItem).where(PriceBookItem.tenant_id == tenant_id)
    items = (await session.execute(stmt)).scalars().all()
    return [
        QuoteResult(sku=item.sku, description=item.description, unit_price=item.unit_price)
        for item in items
    ]


async def get_quote(session: AsyncSession, request: QuoteRequest) -> QuoteResult:
    """Raises `SkuNotFoundError` if no price book item matches — callers
    (the graph) decide what that means for the conversation (ask again,
    escalate), this tool's only job is an honest tenant-scoped lookup.
    """
    stmt = select(PriceBookItem).where(
        PriceBookItem.tenant_id == request.tenant_id, PriceBookItem.sku == request.sku
    )
    item = (await session.execute(stmt)).scalar_one_or_none()
    if item is None:
        raise SkuNotFoundError(request.sku)

    return QuoteResult(sku=item.sku, description=item.description, unit_price=item.unit_price)
