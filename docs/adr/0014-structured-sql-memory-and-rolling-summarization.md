# 0014. Structured SQL long-term memory, actual transcript recording, and threshold-triggered rolling summarization

- Status: Accepted
- Date: 2026-11-29
- Module: M6

## Context

Thread-level state already exists (`CallState`/`calls.state_snapshot`, M4) — the actual gap found while scoping this module is that `call_turns`, the table M1 built specifically to hold each utterance of a call, has never been written to by M4 or M5. No call has a transcript today. Separately, nothing lets a RETURNING customer's history (past jobs, equipment on file) inform a new call — every caller is treated as a stranger, a real gap for a product whose value partly depends on continuity. And nothing bounds context growth for a long call — the diagnosis/phrasing prompts would grow linearly with transcript length with no limit if turn history were ever included naively.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Structured SQL lookup for long-term memory** | Fast, $0, matches the data's actual size (a handful of rows per customer) | None meaningful at this scale |
| Vector-embedded semantic search over customer history (M3-style RAG) | Would scale to a large per-customer history | Solves a scale problem this data doesn't have; unjustified new infrastructure |
| No long-term memory | Simplest | Defeats a real use case — recurring customers get zero continuity |
| **Rolling LLM summarization, triggered by an actual length estimate past a real threshold** | Bounds context growth only when it's actually needed; no wasted calls on short conversations | A lossy summary could drop a safety-relevant detail if not prompted carefully |
| Always include the full raw transcript | No extra complexity | Unbounded token cost; breaks down on exactly the long calls this module exists for |
| Fixed-size sliding window (drop old turns, no summary) | Simple | Strictly worse than summarizing — loses information with nothing compensating |

## Decision

1. Actually write `call_turns` — every caller utterance and every agent spoken response, from the WebSocket handler (M5), closing the gap rather than building something new.
2. A structured SQL query (`load_property_memory`) returns a small, tenant-scoped set of past jobs/equipment for a property, formatted into the diagnose node's prompt as explicitly hedged background ("on file, may be outdated") — never as settled fact, and always run BEFORE the diagnosis LLM call so it can actually inform the diagnosis, not just annotate one already reached.
3. Rolling summarization triggers on an actual estimated-token-length check of the accumulated transcript, not a turn count, and the summarization prompt is explicitly instructed to preserve safety-relevant statements verbatim, never compress them away.

## Consequences

**Positive:** recurring customers get continuity without new infrastructure; every call now has a real, queryable transcript; long calls stay bounded without a flat, failure-prone turn-count heuristic; memory is defensively framed so a stale fact can't silently override a fresh diagnosis.

**Negative:** `diagnose` now depends on one more DB query and a slightly larger prompt (the memory block) — a small, acceptable latency/cost increase given it's a single indexed lookup.

**Revisit trigger:** if per-customer history ever grows large enough that a flat recency-ordered SQL query stops being the right retrieval shape (unlikely for this product's scale) — that's the point semantic search over customer history would actually earn its cost.

## Interview talking point

"I treated long-term customer memory as a retrieval problem at the SCALE it actually is — a handful of structured rows per customer, not an unstructured corpus — so a plain indexed SQL query beats reaching for the same RAG machinery I built for the knowledge base. And summarization is triggered by an actual length estimate, not a turn count, specifically because ten one-word turns and two long diagnostic turns cost wildly different amounts of context — a turn-count rule would summarize at the wrong time in both directions."
