# 0006. NULLIF guard in the RLS policy, for pooled-connection GUC placeholders

- Status: Accepted
- Date: 2026-11-28
- Module: M1

## Context
After fixing ADR 0005's role issue, one of the two RLS integration tests still failed — but with a different, non-security error: `invalid input syntax for type uuid: ""` inside the policy's `current_setting('app.current_tenant', true)::uuid` expression, on a session that deliberately never set the tenant context (the "forgot to scope it" test case).

The cause is a specific Postgres behavior with custom (non-extension) GUC parameters under connection pooling: the first time any transaction on a given *physical* connection references `app.current_tenant` — even via `SET LOCAL` / `set_config(..., true)`, which only rolls back the *value* at transaction end — Postgres registers a placeholder for that setting on the connection. A later, genuinely unscoped transaction that reuses the same pooled connection then gets an **empty string** from `current_setting(..., true)`, not `NULL`. Casting `''::uuid` raises an error instead of safely excluding rows.

This only shows up with a real connection pool reusing physical connections across transactions that do and don't set the tenant context — exactly the scenario a background job or a buggy handler would hit in production, and exactly why this was only caught by an integration test against a live database, not by the unit tests or by reading the policy SQL.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| Leave the cast as-is, treat the error as acceptable | No code change | An un-scoped query crashes instead of failing closed with zero rows — a worse failure mode than "sees nothing", and inconsistent with the explicit "fail closed" guarantee from ADR 0003 |
| Use a connection pool setting that resets custom GUCs fully between uses (e.g. `DISCARD ALL` on checkin) | Fixes it at the pool layer | Heavier-handed, discards other session state too, and still depends on pool-implementation details rather than the policy being correct on its own |
| **`NULLIF(current_setting('app.current_tenant', true), '')::uuid`** ✅ | Fixes it exactly where the ambiguity is — in the expression that has to handle both "never touched" and "touched then reset" as the same "no tenant" case; no dependency on pool configuration | One more thing to remember if the policy expression is ever rewritten from scratch |

## Decision
`NULLIF(..., '')` collapses both NULL (truly never set) and `''` (the pooled-connection placeholder case) to NULL before the cast, so `tenant_id = NULL` is false either way and the query returns zero rows — preserving the exact fail-closed guarantee from ADR 0003 regardless of which of the two empty states Postgres happens to be in. Shipped as a new migration that replaces the policy (migrations are a historical record; the original migration was not edited in place).

## Consequences
- Positive: both integration tests pass against the live database — the core isolation case and the fail-closed-when-unscoped case.
- Positive: documents a genuinely non-obvious Postgres behavior (custom GUC placeholders surviving `SET LOCAL` rollback) that would otherwise resurface as a confusing production error under real traffic and pooling.
- Negative: none significant — the fix is narrowly scoped to the one expression where the ambiguity lives.
- Revisit when: never, really — this is now the correct general-case expression for any custom-GUC-based RLS policy under connection pooling, not a stopgap.

## Interview talking point
"A second integration test failed with a UUID cast error, not a security failure — an un-scoped session errored instead of seeing zero rows. I traced it to a real Postgres subtlety: a custom GUC's 'placeholder' survives a SET LOCAL rollback on a pooled connection, so a later unscoped transaction on the same physical connection sees an empty string, not NULL. I fixed the policy expression with NULLIF rather than touching the pool configuration, because the ambiguity is in what the policy assumes about current_setting's return value, not in how the pool is configured — and it's the kind of bug that only a real integration test against connection pooling, not a unit test, would ever surface."
