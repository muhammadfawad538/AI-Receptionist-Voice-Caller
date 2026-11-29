# 0010. LangGraph for agent orchestration, with persisted state, contract tools, idempotency, and a hard HITL gate

- Status: Accepted
- Date: 2026-11-29
- Module: M4

## Context

M2 gave us a reliable LLM gateway; M3 gave us a RAG tool that can answer diagnosis questions with citations. Neither *acts* — a real call needs a sequence of steps (greet, diagnose, quote, check availability, book) where some steps have real-world side effects (booking a technician, applying a discount, dispatching an emergency crew) and some outcomes must be approved by a human before they happen at all.

Constraints that shape this decision: **$0 budget, no GPU, low-spec Windows PC** (ruling out anything needing its own heavy worker infrastructure), **multi-tenant** (every state object and tool call must stay tenant-scoped, same as M1's RLS), and a near-term goal of plugging this into M5's real-time voice path, where a human approval might take anywhere from seconds to minutes while the caller is still on the line or has already hung up.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **LangGraph** | Explicit typed state + node/edge graph, independently testable without an LLM in the loop; pure Python, $0, no GPU/Docker; first-class interrupt/resume fits HITL | New mental model to learn (nodes/edges/state vs. a loop) |
| Raw prompt loop (hand-rolled `while`) | Simplest to start; zero new dependencies | State management becomes ad-hoc dicts almost immediately; "did we route correctly" is buried in string-matched LLM output, not independently testable |
| Vendor-native agents SDK (OpenAI/Anthropic style) | Low effort to start | Orchestration model is tied to one provider, working against M2's whole point (provider-agnostic Gateway); pause/resume and custom approval gates are typically bolted on, not first-class |
| Full workflow engine (Temporal, Prefect) | Strong durable-execution guarantees, built-in crash recovery | Needs its own worker process/infra; self-hosting is too heavy for this machine, and a cloud tier would be solving a durability problem this project's call volume doesn't actually have |

## Decision

Use **LangGraph** for the call graph. Call state (`CallState`, a typed Pydantic model) is persisted to Postgres at every node transition, not just held in memory. Every side-effecting tool (quote, check-availability, booking) takes a strict Pydantic contract and an idempotency key threaded from the call/turn ID. The graph tracks three separate counters — node visits, LLM calls, and side-effecting tool calls — each with its own hard cap. High-impact outcomes (emergency dispatch, discounts past a threshold) route to a dedicated `await_approval` node that the graph has no edge out of except "approved" or "denied," both recorded in Postgres by a human action, never inferred by the agent itself.

## Consequences

**Positive:** call flow is unit-testable independent of the LLM (feed a `CallState`, assert the routing); a crashed process or a caller hang-up doesn't destroy an in-flight approval, since the next read of that call's state comes from Postgres, not a dead Python object; idempotency keys mean retried tool calls (network flakiness, LLM retry) can't double-book; the three-way step cap closes the specific gap where a single cap (e.g. "total steps") lets a chatty-but-harmless loop or a side-effect-only loop slip through uncapped on the other two dimensions.

**Negative:** more moving parts than a `while` loop for a call flow this size today; the team (the author) pays a learning cost adopting LangGraph's node/edge/state model instead of writing something bespoke.

**Precision found during M4's own staff review:** "persisted at each node transition" is true at flush granularity, not commit granularity — `_persist()` only flushes within whatever transaction the CALLER already has open. If one `ainvoke()` call runs several nodes back-to-back inside ONE caller-opened transaction (as a normal, non-emergency call does today — greet through book in a single invocation), a crash mid-invocation loses all of it, not just the work after the last completed node. The guarantee this ADR actually delivers is: **a call survives a crash at the granularity the CALLER chooses to commit at** — which is exactly right for `await_approval` specifically (every test, and the intended real usage, gives it its own committed invocation, because that's the one wait genuinely open-ended enough to matter), but is NOT automatically true for every node in between on a single happy-path burst. M5, when it drives this graph from the real voice loop, should commit (i.e. use a fresh `ainvoke()` inside its own transaction) at least once per caller turn — which is also the natural granularity a turn-based voice conversation already wants, not an extra constraint imposed by this ADR.

**Revisit trigger:** if call volume or flow complexity ever genuinely needs durable, crash-proof execution across process restarts mid-step (not just resumable approval waits) — that's the point where a workflow engine like Temporal would earn its infrastructure cost instead of solving a problem we don't have yet.

## Interview talking point

"I chose LangGraph because the hard part of a dispatch agent isn't getting an LLM to decide what to do next — it's making sure a human-in-the-loop approval for an emergency dispatch or a discount is a property of the graph's structure, not a prompt instruction the model could be talked out of. Combined with idempotency keys on every side-effecting tool and state persisted to Postgres at each transition, a caller hanging up mid-approval or a process restarting mid-call doesn't lose or duplicate anything — the graph just resumes from exactly where the data says it was."
