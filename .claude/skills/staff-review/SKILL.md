---
name: staff-review
description: Staff-engineer PR review checklist for this AI agent project — edge cases, latency/cost, prompt injection, tool permissions, PII, tenant isolation, test coverage. Use at the end of each module (Step D of module-loop) or when the user asks for a review of their code.
---

# Staff review

Review the changed code (`git diff` against the module's start, or the files named) like a staff engineer at an AI startup. Read the actual code; do not review from memory.

## Checklist
**Correctness & edge cases**
- Empty/oversized/malformed inputs, unicode, timezones (bookings!), concurrency and races (two calls booking one slot).
- Error paths: every external call has a timeout, bounded retries with backoff and jitter, and a clear failure result.

**Latency & cost**
- Blocking calls in async paths; N+1 queries; missing indexes.
- LLM calls: right model tier for the job, token budget respected, prompts not bloated, caching where it is safe.
- Voice path: does anything add avoidable latency before the first spoken token?

**Security**
- Prompt injection: untrusted text (caller speech, documents) never treated as instructions; tool calls validated against strict schemas.
- Least privilege: each tool can only do its one job, scoped to the tenant.
- PII: not logged, not sent to providers beyond need; redaction in place.
- Secrets: only from settings; nothing in code, logs or tests.

**Multi-tenancy**
- Every query is tenant-scoped; RLS policies exist and are tested with a cross-tenant test.

**Reliability**
- Idempotency keys on side effects; agent step caps; graceful degradation when a provider is down.

**Tests & quality**
- Unit tests for logic, integration tests for DB/API, eval coverage for agent behavior. Tests assert behavior, not implementation.
- Types pass `mypy --strict`; ruff clean; names and module boundaries match `CLAUDE.md`.

## Output format
A table of findings ranked by severity: **blocker / should-fix / nit**, each with `file:line`, the concrete failure scenario, and the fix. End with a short "what's good" list and a verdict: ✅ approve, or 🔁 changes required. You can also suggest running the built-in `/security-review` on risky modules (M4, M7).
