# 0005. Least-privilege app role, separate from the migrations/owner role

- Status: Accepted
- Date: 2026-11-28
- Module: M1

## Context
ADR 0003 committed to enforcing tenant isolation with Postgres Row-Level Security. After writing and applying the RLS migration (`ENABLE`/`FORCE ROW LEVEL SECURITY` + a correct policy, all verified present via `pg_class`/`pg_policies`), integration tests against the real database still showed every row visible with no tenant context set — RLS appeared to do nothing.

Diagnosis: `SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user` showed `neondb_owner` (the role the app was connecting as) has `rolbypassrls = true`. Postgres never applies RLS to a role with `BYPASSRLS`, regardless of `FORCE ROW LEVEL SECURITY` — that clause exists specifically to subject the *table owner* to RLS, but it has no effect on a role that bypasses RLS outright. Creating a second role through Neon's own dashboard ("Add role") turned out to have the same problem — Neon grants `BYPASSRLS` to every role it creates that way, not just the default owner.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| Keep using the owner role for everything | Simple | RLS is permanently inert for the app — the entire tenant-isolation guarantee from ADR 0003 would be fake |
| Revoke BYPASSRLS from the owner role directly | Minimal change | Tried it: `ALTER ROLE neondb_owner NOBYPASSRLS` → `permission denied to alter role`. Neon's control plane owns that role; we can't change its attributes |
| Create a second role via Neon's dashboard | Easy UI flow | Also gets `BYPASSRLS` automatically — doesn't solve the problem, confirmed by directly querying `pg_roles` |
| **Create the app role via plain SQL (`CREATE ROLE ... NOBYPASSRLS`), run by the owner, which has `CREATEROLE`** ✅ | Verified to actually produce `rolbypassrls = false`; fully reproducible as a migration, no manual dashboard step required for anyone else running this project | The owner role lacks `ADMIN OPTION` on roles Neon's dashboard creates, so the old throwaway dashboard-created role can't be dropped via SQL — left alone, harmless (no privileges, no data) |

## Decision
Migrations (`DATABASE_URL`, the owner role) create a new role, `dispatch_app`, via raw `CREATE ROLE ... NOBYPASSRLS NOSUPERUSER` SQL — not through any provider dashboard — then grant it `SELECT/INSERT/UPDATE/DELETE` on all tables plus default privileges for tables created by future migrations. The role is created with **no password** in the migration (a password is a secret; migrations are checked into git). A separate script, `scripts/provision_app_role.py`, generates a strong random password, sets it directly against the database, and writes the resulting connection string to `.env` as `APP_DATABASE_URL` — never printing the secret.

`dispatch.db.session` now exposes two engine factories: `create_engine()` (the app's — `APP_DATABASE_URL`, least privilege, actually subject to RLS) and `create_migrations_engine()` (Alembic's — `DATABASE_URL`, owner, needed for DDL/policy management). The running application, and every RLS-dependent test, must use `create_engine()`.

## Consequences
- Positive: RLS now actually does something — verified by two integration tests against the live database, one of which failed loudly (not silently) on the first attempt, which is exactly the signal that caught this bug before it shipped.
- Positive: the role-creation path is fully "as code" (a migration + a documented script), not a manual dashboard click a future reader of this repo couldn't reproduce.
- Negative: two connection strings to manage instead of one; a developer who reaches for `DATABASE_URL` out of habit in application code would silently defeat RLS again — mitigated by naming (`create_engine` vs. `create_migrations_engine`) and by this ADR.
- Revisit when: moving to a Postgres provider where the default/dashboard-created role doesn't carry `BYPASSRLS` — the role split is still good practice (least privilege) even then, but the specific Neon workaround (raw SQL instead of dashboard) would no longer be the reason for it.

## Interview talking point
"After writing what looked like a correct RLS policy, an integration test against the real database showed it wasn't filtering anything. I diagnosed it by querying `pg_roles` directly rather than re-reading my policy code, which showed the role the app connected as had BYPASSRLS — a role attribute that makes Postgres skip RLS unconditionally, which FORCE ROW LEVEL SECURITY doesn't override. The fix was the standard production pattern anyway: migrations run as an admin/owner role, and the live application connects as a separate, least-privilege role. I generate that role's password in a small script, never in a file checked into git, and I keep two distinct engine factories in code so it's obvious which one anything should use."
