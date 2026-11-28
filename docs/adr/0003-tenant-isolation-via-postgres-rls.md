# 0003. Tenant isolation via Postgres Row-Level Security, not app-code filtering

- Status: Accepted
- Date: 2026-11-28
- Module: M1

## Context
The dispatcher is multi-tenant: multiple trade businesses share the same database and application. Every table that stores a tenant's data must guarantee one tenant's agent, API caller or background job can never see another tenant's rows — not even through a future bug, a new endpoint someone forgets to scope, or a debug script run by hand. We have exactly one free Postgres instance (Neon), so per-tenant databases or schemas aren't an option for this project.

## Options considered
| Option | Isolation guarantee | Cost/complexity | Fits a single free Postgres instance? |
|---|---|---|---|
| App-code `WHERE tenant_id = ...` filtering by convention | Weak — one missed filter leaks data; depends on every developer, every time, forever | Lowest effort now | Yes, but it's the wrong trade for a project meant to demonstrate production practice |
| Database-per-tenant | Strongest | Needs N databases; can't demo with one free instance | No |
| Schema-per-tenant | Strong | Multiplies migrations per tenant; connection pooling gets awkward | Poor fit |
| **Shared tables + Postgres Row-Level Security (RLS)** | Strong, enforced by the database engine itself; survives application bugs | One-time setup (policies + a `SET LOCAL app.current_tenant` convention per transaction); every tenant-owned table needs a `tenant_id` column | Yes — this is the standard real-world pattern for exactly this constraint |

## Decision
Every tenant-owned table carries a `tenant_id` column. RLS is enabled on each with a policy comparing `tenant_id` to `current_setting('app.current_tenant')::uuid`. Request/call-handling code sets this with `SET LOCAL` (transaction-scoped, not connection-scoped) at the start of each transaction. Shared reference data with no single tenant owner (e.g. a future equipment catalog) does not get `tenant_id` or RLS — that would be the wrong model for data nobody tenant-exclusively owns.

## Consequences
- Positive: a bug in a new query or endpoint can leak at most nothing new — Postgres itself won't return another tenant's rows, regardless of what SQL the app generates.
- Positive: an unscoped session (e.g. a background job that forgot to set the tenant) fails closed — it sees zero rows, never every tenant's rows. This is tested explicitly.
- Negative: `SET LOCAL` must be set on every transaction that touches tenant data; this is a one-time pattern (a session dependency / middleware), not something each endpoint author has to remember per query.
- Negative: RLS policies are an extra thing to test and keep in sync with the schema — a cross-tenant test exists for exactly this reason.
- Revisit when: real multi-region or per-tenant-database isolation requirements emerge (e.g. a tenant needs data residency guarantees RLS can't give them) — that would need actual DB-per-tenant and supersede this ADR.

## Interview talking point
"I enforced tenant isolation at the database layer with Postgres Row-Level Security, not just application-level query filters. Every tenant-owned table carries tenant_id, and request handling sets a transaction-scoped session variable the RLS policy checks. That means even a buggy or missing WHERE clause in a new endpoint can't leak another tenant's data — I verified this with a test where a session that never sets the tenant context gets zero rows back, not every tenant's rows, which is the safe failure direction."
