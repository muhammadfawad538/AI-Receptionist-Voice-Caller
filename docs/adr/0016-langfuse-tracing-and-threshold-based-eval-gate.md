# 0016. Langfuse tracing, a real golden-set eval suite, and a threshold-based CI gate

- Status: Accepted
- Date: 2026-11-30
- Module: M8

## Context

Every test in this project so far proves the deterministic code paths work — booking happens once, RLS isolates tenants, a cancelled task cleans up correctly. None of it measures whether the LLM's actual output quality holds up over time. A prompt edit, a model deprecation, or a provider swap could silently degrade retrieval accuracy or answer quality with zero exceptions thrown — every existing test would stay green. Separately, Langfuse has been committed to the stack since M0 (ADR 0001) and never wired in, the same kind of long-deferred gap Upstash Redis was before M7 — and it's also exactly the tool that would close M7's own deferred finding (an outage and a misconfiguration sharing one log event name, indistinguishable in simple count-based alerting).

## Options considered

| Decision | Options | Why |
|---|---|---|
| Tracing | Langfuse Cloud (chosen, already committed) vs. nothing | $0 free tier, built-in cost/latency per trace — this is just finally doing the already-made M0 decision |
| Eval scope | Retrieval (recall@k/MRR) + combined trajectory/groundedness against real scripted scenarios (chosen) vs. LLM-simulated multi-turn callers | The current graph has no multi-turn clarifying-dialogue loop at all (M6 Step A) — simulating one would test a capability that doesn't exist yet |
| CI gate threshold | Derived from the eval suite's own observed real pass rate, run repeatedly first (chosen) vs. an arbitrary round number | This project's real providers have measurable, already-documented flakiness (Gemini 503s, network blips) — a threshold not grounded in that reality is either a constant false blocker or loose enough to hide a real regression |

## Decision

Langfuse Cloud wired into the Gateway (a span per LLM call: provider, model, tokens, latency, cost) and the call graph (a span per node, matching the same checkpoints `persist_call_state` already uses) — optional via settings, same fail-gracefully pattern as every other provider in this project. A retrieval eval suite (recall@k, MRR) against a labeled golden set built from the real documents and questions already proven throughout M3-M6's own end-to-end tests. A combined trajectory + groundedness eval suite against a handful of real scripted scenarios run through the real graph. A `uv run pytest -m eval` command, matching the `eval` marker and CI exclusion already registered since M0, with a CI gate whose threshold is derived from actually running the suite repeatedly first and observing its real baseline pass rate — not picked arbitrarily.

## Consequences

**Positive:** output quality regressions (not just code regressions) now have a test that would actually catch them; Langfuse closes both the M0 stack gap and the M7 alerting-granularity deferral at once; the CI gate's threshold is grounded in this project's own real, observed behavior, not an arbitrary number.

**Negative:** eval runs cost real LLM calls (time and free-tier quota) — kept out of the normal, every-PR CI path for exactly that reason, same reasoning that's kept integration tests separate since M0.

**Revisit trigger:** if this product ever gets real production traffic, the eval golden set and the CI threshold should be revisited against real usage patterns, not just the scripted scenarios built here.

## Interview talking point

"I noticed every test in this project proved the deterministic code paths worked but nothing measured whether the LLM's actual output quality held up — so I built eval suites specifically to catch silent quality regressions a green test suite would miss. And I didn't pick the CI gate's threshold out of thin air: I ran the suite repeatedly against the real stack first, observed its natural pass rate including the real flakiness I'd already documented all project, and set the threshold from that — a number not grounded in how the system actually behaves is either a constant false alarm or loose enough to let a real regression through."
