"""enable row level security

Revision ID: a16de75d38dc
Revises: 7f1b6bab52f5
Create Date: 2026-11-28 10:41:35.073364

SQLAlchemy's ORM has no concept of RLS policies — they're hand-written raw
SQL, not something `autogenerate` can produce. See docs/adr/0003.

Two details that are easy to get wrong and would silently defeat this
migration entirely:

1. `FORCE ROW LEVEL SECURITY`, not just `ENABLE`: Postgres exempts a table's
   OWNER from its own RLS policies by default. Our app connects as the role
   that owns these tables (Neon's default single-role setup), so without
   FORCE, every policy below would be a no-op for our own application —
   RLS would still work against some hypothetical non-owner role, but not
   against the connection that actually matters.

2. A single `USING (...)` clause, no separate `WITH CHECK`: Postgres applies
   USING to SELECT/UPDATE/DELETE visibility, and WITH CHECK to validate
   INSERT/UPDATE. When WITH CHECK is omitted, Postgres reuses the USING
   expression for it too — so one clause already blocks a tenant from
   inserting a row tagged with another tenant's id, not just from reading
   one.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a16de75d38dc"
down_revision: str | Sequence[str] | None = "7f1b6bab52f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Every tenant-owned table as of this migration. A later table gets its own
# migration, not an edit to this one — migrations are a historical record,
# not a living "current schema" description.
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


def upgrade() -> None:
    """Upgrade schema."""
    for table in TENANT_SCOPED_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
            USING (tenant_id = current_setting('app.current_tenant', true)::uuid)
            """
        )


def downgrade() -> None:
    """Downgrade schema."""
    for table in TENANT_SCOPED_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
