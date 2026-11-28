# 0007. DB command timeout and explicit connection pool sizing

- Status: Accepted
- Date: 2026-11-28
- Module: M1

## Context
A staff review of M1 found that `ping()` (used by `/health/ready`) and every other query through the app's engine had no timeout at all. A database that's *hanging* rather than *down* — lock contention, a slow query, a stuck Neon compute — would block the caller indefinitely. For a health check specifically, that's a worse failure mode than a real outage: a readiness probe that never responds can't even be told apart from the process being frozen. The same review found connection pool sizing left at SQLAlchemy's implicit defaults, which was never a deliberate choice.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| Leave it as-is | No change | A hang anywhere blocks forever; already identified as the concrete failure scenario above |
| `asyncio.wait_for(...)` wrapped around each call site (e.g. just `ping()`) | Simple, local | Only fixes the one call site it's added to — every other query through the engine stays unbounded |
| **`command_timeout` in `connect_args` (asyncpg-level), applied once in `_build_engine`** ✅ | Covers every query through the engine uniformly, not just the ones someone remembers to wrap | One flat timeout for all queries; a genuinely slow-but-legitimate query (e.g. a large report) would need its own override later |

## Decision
`Settings.db_command_timeout_seconds` (default 10s) is passed as asyncpg's `command_timeout` in `connect_args`, applied in `dispatch.db.session._build_engine` — so both `create_engine()` and `create_migrations_engine()` get it automatically. Pool sizing (`db_pool_size=5`, `db_max_overflow=5`) is likewise made explicit in `Settings` and passed to `create_async_engine`, instead of relying on SQLAlchemy's implicit defaults (5 + 10 overflow) — sized down for a single low-traffic process on a free-tier Postgres instance with its own connection cap.

## Consequences
- Positive: a hung query now fails after 10s instead of hanging the caller forever; `/health/ready` can actually report "degraded" instead of just not responding.
- Positive: pool size is a config value with a documented reason, not an accident of omission.
- Negative: any future legitimately-slow operation (a bulk import, a long report query) needs its own explicit timeout override, not the engine-wide default — a reasonable trade at this project's current scale.
- Revisit when: real concurrency numbers exist from load-testing M4/M5's agent workflows — `db_pool_size`/`db_max_overflow` should be re-tuned against actual data, not the placeholder values set here.

## Interview talking point
"I set an explicit command timeout at the connection level, not just at individual call sites, so every query through the engine — not only the ones I remembered to wrap — fails fast instead of hanging indefinitely. I also made connection pool sizing an explicit, documented config value instead of leaving it at the ORM's implicit defaults, which matters on a free-tier database with its own connection cap."
