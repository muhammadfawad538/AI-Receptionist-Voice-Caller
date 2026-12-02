# 0022. IT-company receptionist persona + conversational intake (reopens M4)

- Status: Accepted
- Date: 2026-12-02
- Module: M4 (reopened), M9 demo content

## Context

The deployed demo surfaced a real gap: the graph treats the caller's very
first sentence as the complete service request and immediately runs
diagnose → quote → check availability → book/approve, with no back-and-
forth. A real receptionist asks a clarifying question before acting.
Separately, the business decided to demo a different persona for this
project — an IT/software consulting company's receptionist (general
inquiries, free discovery-call booking, existing-client support tickets,
critical-outage escalation) — rather than HVAC/plumbing dispatch.

Three scopes were considered for the persona change (Tier A: content/
prompts only; Tier B: + small structural accommodations; Tier C: full
rename of every HVAC-flavored concept throughout the codebase — tables,
columns, every ADR, every test, `CLAUDE.md` itself). Tier C was rejected:
it's mechanical churn across dozens of files that adds no new engineering
capability — the portfolio-relevant work (RAG, multi-tenant RLS, the HITL
approval gate, auth, observability) is domain-agnostic and doesn't care
what a `Technician` row is conceptually standing in for.

## Decision

**Tier A + B.** Internal names (`Technician`, `Job`, `PriceBookItem`,
`diagnose`) stay exactly as they are — implementation detail, never
user-facing. What changes:

1. **New conversational intake stage**, before diagnosis. A deterministic
   turn-budget (not LLM-judged) caps how many clarifying questions the
   agent can ask — matching the pasted persona's own "2 follow-up
   questions max" rule for support tickets — after which it proceeds with
   whatever thin information exists rather than stalling the call.
   Skipped entirely when `is_emergency` is set, preserving the existing
   fast-track-to-dispatch guarantee for anything urgent.
2. **Conditional quoting** — the `quote` node becomes optional. A free
   discovery-call booking skips it entirely; existing-client billable
   support keeps it.
3. **Optional `property_id`** — an IT client has no physical service
   address. The column becomes nullable; `Job`/`CallState` tolerate its
   absence.
4. **New prompts and seed content** reflecting the IT-company persona
   (services, discovery-call booking, support intake, P1 outage
   escalation) replacing the HVAC manual/price-book demo content.

## Consequences

Positive: the demo now has a real multi-turn conversation instead of
"say one sentence, get booked instantly," and the clarification-limit
behavior is exactly what a real receptionist (and the pasted spec) calls
for. The underlying architecture proves itself domain-agnostic — the same
tenant/RLS/approval/dashboard machinery works for a materially different
business with only content and two small schema/logic changes, which is
itself a demonstrable strength, not a workaround.

Negative: internal naming (`Technician`, `diagnose`, `Job`) no longer
matches the demoed business on the surface — a reader of the raw schema
sees HVAC-shaped names serving an IT-consulting demo. Acceptable: no
external interviewer or user ever sees table names, only the spoken
conversation and the dashboard's own UI copy.

Revisit trigger: if this project's business framing becomes permanent
(not just a demo variant) and the mismatch genuinely confuses future
contributors reading the schema, Tier C renaming would be the fix then —
not preemptively now.

## Interview talking point

"When I needed a different business persona for a demo, I deliberately
didn't rename the schema to match — `Technician`/`Job`/`PriceBookItem`
are implementation details nobody outside the codebase ever sees. What I
did change was the actual conversation logic: I added a real multi-turn
intake step with a deterministic clarification-turn budget, because the
system was treating one sentence as a complete service request, which
isn't how a real receptionist works. That the same tenant-isolated,
approval-gated architecture adapted to a different business with two
small schema tweaks and new content, not a rebuild, is the part I'd
actually point to as evidence the design was sound."
