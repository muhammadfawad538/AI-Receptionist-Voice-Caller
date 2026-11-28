"""fix tenant isolation policy for pooled connection guc placeholder

Revision ID: 609e3a5bc9b4
Revises: d3479dad6f9d
Create Date: 2026-11-28 11:11:47.843662

The original policy (alembic/versions/..._enable_row_level_security.py)
casts `current_setting('app.current_tenant', true)` directly to `::uuid`,
assuming an unset setting always returns NULL. That assumption broke under
a REAL connection pool, caught by an integration test against the live
database:

Postgres registers a "placeholder" for a custom GUC (one not defined by an
extension, like `app.current_tenant`) the first time any session on a given
physical connection references it — even via `SET LOCAL` / `set_config(...,
true)`, which only rolls back the VALUE at transaction end, not the
placeholder's existence. A later, genuinely unscoped transaction that
reuses that same pooled connection then sees an empty string (the
placeholder's default), not NULL, for `current_setting(..., true)`. Casting
'' directly to ::uuid raises `invalid input syntax for type uuid`, instead
of safely excluding rows.

Fix: `NULLIF(..., '')` collapses both "never touched" (NULL) and
"touched-then-reset on a reused connection" ('') to the same NULL, which
the comparison then safely treats as "no tenant" (zero rows), preserving
the fail-closed guarantee from docs/adr/0003 either way.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "609e3a5bc9b4"
down_revision: str | Sequence[str] | None = "d3479dad6f9d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SCOPED_TABLES = (
    "customers",
    "price_book_items",
    "technicians",
    "users",
    "availability_slots",
    "calls",
    "properties",
    "call_turns",
    "equipment",
    "jobs",
    "approvals",
    "bookings",
)

OLD_EXPRESSION = "tenant_id = current_setting('app.current_tenant', true)::uuid"
NEW_EXPRESSION = "tenant_id = NULLIF(current_setting('app.current_tenant', true), '')::uuid"


def upgrade() -> None:
    """Upgrade schema."""
    for table in TENANT_SCOPED_TABLES:
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({NEW_EXPRESSION})")


def downgrade() -> None:
    """Downgrade schema."""
    for table in TENANT_SCOPED_TABLES:
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({OLD_EXPRESSION})")
