"""add RLS-bypassing login lookup view for users

Revision ID: ddb96133764a
Revises: e217c1afd2d9
Create Date: 2026-11-30 10:57:08.172286

Login has to resolve WHICH tenant an email belongs to before it can open a
correctly-scoped session (docs/adr/0017) — but `users` carries the standard
`tenant_isolation` RLS policy (docs/adr/0003), and an "unscoped" query
through the least-privilege `dispatch_app` role doesn't see every tenant's
rows, it sees ZERO rows: `current_setting('app.current_tenant', true)` is
NULL with no GUC set, and `tenant_id = NULL` is never true. This was
confirmed directly, the hard way, by a real integration test
(test_rls.py::test_unscoped_session_sees_zero_rows_not_every_tenants_rows)
failing a brand-new login test the same way — proof the fail-closed
guarantee from M1 actually holds, which is exactly why this view, not a
weaker policy, is the fix.

A VIEW is the standard, sanctioned Postgres mechanism for a narrow, curated
RLS bypass: unless a view sets `security_invoker = true` (NOT done here,
deliberately), queries through it are checked against the VIEW OWNER's
privileges, not the querying role's. This view is created by the
migrations/owner role (same role docs/adr/0005 says has BYPASSRLS on this
Neon project) — so `dispatch_app` can query it and see every tenant's rows,
without `dispatch_app` itself gaining BYPASSRLS.

The exposure is deliberately minimal: `user_id`/`tenant_id`/`email` only.
`password_hash` is NOT exposed here — the login router uses this view only
to learn which tenant an email belongs to, then opens a real
`tenant_session` for that tenant to fetch the full (RLS-protected) `User`
row, including the hash, for the actual password check. If this view ever
exposed `password_hash` directly, any future SQL-injection bug anywhere in
the app (which the `dispatch_app` role could reach) could dump every
tenant's password hashes in one query instead of none.
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ddb96133764a"
down_revision: Union[str, Sequence[str], None] = "e217c1afd2d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APP_ROLE = "dispatch_app"
VIEW_NAME = "user_login_lookup"


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        f"CREATE VIEW {VIEW_NAME} AS "
        "SELECT id AS user_id, tenant_id, email FROM users"
    )
    op.execute(f'GRANT SELECT ON {VIEW_NAME} TO "{APP_ROLE}"')


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(f'REVOKE SELECT ON {VIEW_NAME} FROM "{APP_ROLE}"')
    op.execute(f"DROP VIEW {VIEW_NAME}")
