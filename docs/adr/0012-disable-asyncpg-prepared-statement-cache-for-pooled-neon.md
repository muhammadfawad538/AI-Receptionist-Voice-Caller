# 0012. Disable asyncpg's prepared-statement cache against Neon's pooled endpoint

- Status: Accepted
- Date: 2026-11-29
- Module: M4

## Context

Our connection strings (`DATABASE_URL`, `APP_DATABASE_URL`) point at Neon's `-pooler` hostname — Neon's PgBouncer-style transaction-mode connection pooler, chosen originally just because it was the connection string Neon's dashboard offered by default. asyncpg, SQLAlchemy's async Postgres driver, caches prepared statement plans per physical connection by default.

This combination has a known, documented incompatibility: in transaction-mode pooling, the "connection" a client holds doesn't correspond to one fixed physical backend — the pooler can hand different logical sessions the same backend, or the same logical session a different backend between transactions. A prepared plan cached against one physical backend can go stale the moment that backend's schema changes underneath it (literally any `ALTER TABLE`), and running into it manifests as `asyncpg.exceptions.InvalidCachedStatementError: cached statement plan is invalid due to a database schema or configuration change`.

This had been a **latent** risk since M1 — nothing had run a live schema migration against an active engine in the same process lifetime until M4 T2/T3's timestamp-column migration did, which is what actually surfaced it (every `INSERT`/`SELECT` after that point failed with the error above, not just the specific altered columns).

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **`statement_cache_size=0` in asyncpg connect args** | Fixes the root incompatibility outright; negligible per-query cost next to a network round trip anyway | None meaningful for this project's scale |
| Switch to Neon's unpooled/direct endpoint | Also fixes it | Direct connections don't scale under concurrent load the way the pooler does — the wrong trade for a project whose whole premise is handling real concurrent calls |
| Retry on `InvalidCachedStatementError` | Papers over symptoms | Leaves the actual incompatibility live; every future migration risks the same class of failure until the stale caches happen to clear |

## Decision

Set `statement_cache_size=0` in the asyncpg `connect_args` for both engines (`create_engine`/`create_migrations_engine`, via the shared `_build_engine`) — asyncpg falls back to unnamed (unprepared) statements, which is exactly the mode transaction-pooled Postgres connections are meant to be used in.

## Consequences

**Positive:** correctness against the pooled endpoint survives live schema changes, which a dispatcher that deploys migrations while serving real calls absolutely will do; both engines share the fix automatically since both go through `_build_engine`.

**Negative:** a small amount of query-planning work moves from "once, cached" to "every call" — immaterial at this project's scale and dwarfed by the network latency to Neon itself.

**Revisit trigger:** if this project ever needs the raw throughput prepared statements give under heavy concurrent load, the correct fix at that point is moving hot-path queries off the transaction-pooled endpoint entirely (a dedicated/session-mode connection), not re-enabling a cache that's unsafe on this endpoint.

## Interview talking point

"I hit a real asyncpg-plus-PgBouncer incompatibility the moment I ran a live schema migration against the app's pooled connection — every query started failing with a stale-prepared-plan error, not just the one I'd changed. Rather than retry around it, I disabled asyncpg's prepared-statement cache for both the app and the migrations engine, which is the documented correct fix for a transaction-pooled endpoint — the alternative, switching off pooling entirely, would have traded away the concurrency headroom pooling exists for in the first place."
