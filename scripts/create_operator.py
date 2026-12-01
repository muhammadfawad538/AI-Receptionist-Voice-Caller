"""One-off operational script: create an operator account (and, optionally,
its tenant) so there's a way to log into the dashboard at all — there's no
self-serve signup by design (M9, docs/adr/0017). Operators are provisioned
by whoever runs this trade business's deployment, not the public.

Run:
    uv run python scripts/create_operator.py --email you@example.com --tenant-name "Acme HVAC"
    uv run python scripts/create_operator.py --email you@example.com --tenant-id <existing-uuid>

Omit --password to be prompted for one (recommended — a password passed
on the command line ends up in shell history).

This script deliberately lives outside src/dispatch — it's an operational
tool run by a human, not application code imported at runtime (same
reasoning as scripts/provision_app_role.py).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import uuid

from sqlalchemy import text

from dispatch.api.auth.security import hash_password
from dispatch.config import get_settings
from dispatch.db.models import Tenant, User
from dispatch.db.session import create_engine, create_session_factory
from dispatch.db.tenant import tenant_session


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--full-name", default=None)
    parser.add_argument("--role", default="operator", choices=["operator", "admin"])
    parser.add_argument("--password", default=None, help="Omit to be prompted (recommended).")
    tenant_group = parser.add_mutually_exclusive_group(required=True)
    tenant_group.add_argument("--tenant-name", help="Create a new tenant with this name.")
    tenant_group.add_argument(
        "--tenant-id", type=uuid.UUID, help="Add this operator to an existing tenant instead."
    )
    args = parser.parse_args()

    password = args.password or getpass.getpass("Password: ")
    if not password:
        raise SystemExit("A password is required.")

    settings = get_settings()
    if settings.app_database_url is None:
        raise SystemExit("APP_DATABASE_URL is not set — see .env.example.")

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        # Through the login-lookup view (alembic/versions/ddb96133764a...),
        # same reasoning as the login router: `email` is unique GLOBALLY,
        # so this has to check across every tenant, not just the one
        # we're about to insert into — which an RLS-scoped query can't do.
        async with factory() as session, session.begin():
            existing = (
                await session.execute(
                    text("SELECT 1 FROM user_login_lookup WHERE email = :email"),
                    {"email": args.email},
                )
            ).first()
        if existing is not None:
            raise SystemExit(f"A user with email {args.email!r} already exists.")

        if args.tenant_id is not None:
            tenant_id = args.tenant_id
        else:
            async with factory() as session, session.begin():
                tenant = Tenant(name=args.tenant_name)
                session.add(tenant)
                await session.flush()
                tenant_id = tenant.id
            print(f"Created tenant {tenant_id} ({args.tenant_name!r}).")

        async with tenant_session(factory, tenant_id) as session:
            session.add(
                User(
                    tenant_id=tenant_id,
                    email=args.email,
                    password_hash=hash_password(password),
                    full_name=args.full_name,
                    role=args.role,
                )
            )

        print(f"Created operator {args.email!r} (role={args.role!r}) for tenant {tenant_id}.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
