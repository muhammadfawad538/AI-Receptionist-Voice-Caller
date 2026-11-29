# 0011. Every timestamp column is timezone-aware (`TIMESTAMPTZ`), project-wide

- Status: Accepted
- Date: 2026-11-29
- Module: M4

## Context

`Base` (M1) had no `type_annotation_map`, so every plain `Mapped[datetime]` column defaulted to Postgres's `TIMESTAMP WITHOUT TIME ZONE` — including `created_at`/`updated_at` on every single table. This went unnoticed through M1-M3 because nothing had yet constructed an explicitly timezone-aware `datetime` and tried to persist or compare it against one of these columns. M4's `AvailabilitySlot.starts_at`/`ends_at` is the first code that does — technician scheduling needs real, unambiguous instants in time — and it failed immediately with `asyncpg.exceptions.DataError: can't subtract offset-naive and offset-aware datetimes`.

This is exactly the failure mode `staff-review`'s own checklist names explicitly: "timezones (bookings!)". A dispatcher scheduling real technicians against real calendars cannot afford a timestamp whose timezone is ambiguous — "2pm" means nothing without knowing 2pm where, and a naive column silently assumes "wherever the reading code happens to assume," which is exactly how booking systems get a technician dispatched an hour off in practice.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Fix `type_annotation_map` on `Base`, migrate every column** | One central fix, every current and future `Mapped[datetime]` column is correct by construction; no per-model vigilance required | Touches every table in one migration (32 columns across 12 tables) |
| Fix only the columns that broke today (`AvailabilitySlot`) | Smaller, faster migration | Leaves the same bug live everywhere else — `Approval.decided_at` (a human's decision, literally needs to prove *when* in HITL auditing) would still be naive; the next module to construct an aware datetime hits the identical bug again |
| Keep naive columns, always strip `tzinfo` before writing | Zero migration | Pushes a footgun onto every future caller forever — someone eventually forgets, and now it's silent data corruption (wrong instant stored) instead of a loud `DataError` |

## Decision

Add `type_annotation_map = {datetime: DateTime(timezone=True)}` to `Base`. Every `Mapped[datetime]` column — present and future — becomes `TIMESTAMPTZ`. Migrated via `ALTER COLUMN ... TYPE timestamptz`, which Postgres interprets using the session's timezone (UTC on Neon, the same timezone every `server_default=func.now()` value was already written in) — a correctness-preserving conversion, not a backfill guess.

## Consequences

**Positive:** no column in this schema can silently mean an ambiguous instant; the bug class is closed everywhere at once, not just where it happened to be noticed first; `Approval.decided_at` (the HITL audit trail M4 depends on) is now actually trustworthy for "when was this approved," not just "approved on some unspecified clock."

**Negative:** a single migration touching 32 columns across every table is a bigger blast radius than the one column that actually broke — judged acceptable here because the alternative is leaving the same landmine under every other table for a future module to step on individually.

**Revisit trigger:** none expected — this is the correct default for a schema with no reason to ever store naive timestamps.

## Interview talking point

"A booking system where 'when' is ambiguous isn't really a booking system — I caught this because M4's availability-checking code was the first thing in the project to construct a real timezone-aware datetime, and Postgres refused to compare it against a naive column. Rather than patch around it locally, I fixed the root cause centrally — one line in the ORM's type map — and migrated every table at once, because the exact same landmine was sitting under `Approval.decided_at`'s audit trail too; it just hadn't been stepped on yet."
