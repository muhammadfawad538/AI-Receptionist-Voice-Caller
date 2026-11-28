"""create least privilege app role and grants

Revision ID: d3479dad6f9d
Revises: a16de75d38dc
Create Date: 2026-11-28 11:04:31.711982

Creates `dispatch_app`: the role the running application (and all
RLS-dependent code/tests) connects as. See docs/adr/0005 for why this is
necessary — Neon's dashboard "Add role" flow grants BYPASSRLS to every role
it creates, which makes Postgres ignore RLS entirely for that role,
regardless of FORCE ROW LEVEL SECURITY. Creating the role via plain SQL
(this migration) instead of the dashboard does NOT get BYPASSRLS, which we
verified directly against the live database before writing this migration.

Deliberately NO PASSWORD is set here. A migration file is checked into git;
a literal password in it would be a committed secret. The role is created
in a "cannot log in with a password yet" state, and a separate script
(scripts/provision_app_role.py), which is not committed output, generates a
real password and sets it with `ALTER ROLE ... PASSWORD` directly against
the database, writing only the resulting connection string to the
(gitignored) .env file.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d3479dad6f9d"
down_revision: str | Sequence[str] | None = "a16de75d38dc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "dispatch_app"


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        f'CREATE ROLE "{APP_ROLE}" LOGIN NOBYPASSRLS NOSUPERUSER '
        "NOCREATEROLE NOCREATEDB NOREPLICATION"
    )
    op.execute(f'GRANT USAGE ON SCHEMA public TO "{APP_ROLE}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{APP_ROLE}"')
    # Applies to tables created by whichever role runs THIS statement — i.e.
    # the migrations/owner role, which is also the role that will create
    # every future table via later migrations. No "FOR ROLE x" needed.
    op.execute(
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public '
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{APP_ROLE}"'
    )


def downgrade() -> None:
    """Downgrade schema."""
    # Default-privilege ACL entries referencing this role count as a
    # dependency — DROP ROLE fails until they're revoked first.
    op.execute(
        f'ALTER DEFAULT PRIVILEGES IN SCHEMA public '
        f'REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM "{APP_ROLE}"'
    )
    op.execute(f'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM "{APP_ROLE}"')
    op.execute(f'REVOKE USAGE ON SCHEMA public FROM "{APP_ROLE}"')
    op.execute(f'DROP ROLE IF EXISTS "{APP_ROLE}"')
