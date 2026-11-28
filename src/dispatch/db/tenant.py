"""Tenant context: the application side of Row-Level Security (docs/adr/0003).

The RLS policies (alembic/versions/..._enable_row_level_security.py) check
`current_setting('app.current_tenant')` on every query. Something has to set
that, once per transaction, before any tenant-owned table is touched — that's
what this module does.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def set_tenant_context(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    """Scope the current transaction's queries to one tenant.

    Uses `set_config(...)` — a normal SQL function call — rather than the
    `SET LOCAL app.current_tenant = ...` statement with the value
    interpolated into the SQL text. `SET` doesn't accept bind parameters,
    so the direct version would mean string-formatting a value into SQL;
    `set_config()` is a regular function call, which does. tenant_id is
    always a UUID we generated ourselves, never raw user input — but
    binding it properly instead of interpolating it is the right habit
    regardless, not a response to a specific threat here.

    The third argument (`true`) is `is_local`: equivalent to `SET LOCAL`,
    scoped to the current transaction only — see docs/adr/0003 for why that
    matters with a pooled connection.
    """
    await session.execute(
        text("SELECT set_config('app.current_tenant', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )


@asynccontextmanager
async def tenant_session(
    factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID
) -> AsyncIterator[AsyncSession]:
    """One transaction, scoped to one tenant: commits on success, rolls back
    on any exception (same guarantee as `db.session.session_scope`), with
    the RLS tenant context set before any other query runs.

    This is what M1 T5's FastAPI dependency and M4's call graph use whenever
    they know which tenant they're acting on — i.e. almost always. A
    deliberately UNSCOPED session (no tenant_id) is the exception, reserved
    for cross-tenant admin operations, and must go through plain
    `db.session.session_scope` instead, naming the reason in a code comment
    at the call site.
    """
    async with factory() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        yield session
