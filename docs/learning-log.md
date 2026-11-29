# Learning log — concepts to revisit

Questions asked at each module's Step B that we deferred instead of answering
in full at the time. Short answers are given here so the record exists; come
back and work through the reasoning yourself when you have time, then you can
delete the "answer" and re-derive it to check yourself.

## M1 — Backend & DB

1. **Why `SET LOCAL`, not `SET`, for the tenant context — given we use a connection pool?**
   Answer: a connection pool reuses the same physical Postgres connection across many different requests over its lifetime. `SET` changes the setting for the rest of that connection's life — so request B, reusing a connection request A used, would inherit request A's tenant unless something reset it. `SET LOCAL` ties the setting to the current transaction only; it's automatically cleared when the transaction commits or rolls back, before the connection goes back in the pool.

2. **A background job queries `jobs` without ever setting `app.current_tenant` — what happens, and why is that the safe direction?**
   Answer: `current_setting('app.current_tenant')` with no value set raises an error (or, if coded with a default, resolves to something no real tenant_id will ever match) — either way the policy returns zero rows rather than every tenant's rows. Failing closed (see nothing) is safe; failing open (see everything) is the breach. We'll write a test asserting exactly this: an unscoped session gets 0 rows, never all rows.
   **Update, confirmed in practice:** the real behavior turned out to be subtler — a *pooled connection* that had ever run `set_config(..., true)` before (even in a different, now-finished transaction) returns an empty string `''`, not `NULL`, on a later unscoped query. The policy needed `NULLIF(..., '')` to treat both cases as "no tenant" safely. See `docs/adr/0006`.

3. **Does a shared `global_equipment_catalog` (not owned by any tenant) need `tenant_id` + RLS?**
   Answer: no — RLS/tenant_id is for data that belongs to exactly one tenant. A shared reference table has no owner to isolate from anyone, so forcing a `tenant_id` on it would be the wrong model (whose ID would you even put there?). The deciding question for any new table: "does this row belong to one tenant, or is it shared reference data everyone reads?" — the former gets `tenant_id` + RLS, the latter doesn't.

## M2 — LLM Gateway

1. **Retry vs. fallback vs. circuit breaker: Groq times out once, then the next call 200ms later succeeds on Groq again — which mechanism fired?**
   Answer: just retry (on the first call, internally — a timeout got one bounded retry which likely succeeded, or the caller simply made a fresh call that happened to work). Fallback didn't need to fire because we never gave up on the provider; the circuit breaker didn't trip because a single timeout isn't enough failures within its window to consider Groq "down" — it only opens after a threshold of failures, not on the first one.

2. **Structured output repair loop: model returns `confidence: "high"` instead of a float — what happens on attempt 1 vs. the last bounded attempt?**
   Answer: attempt 1 fails Pydantic validation, and the gateway sends the model a repair prompt quoting the exact validation error ("confidence must be a float, got str 'high'") so the model can self-correct — this works far better than a generic "try again." If the last allowed attempt still fails, the gateway must raise a typed, specific exception (not return a half-valid object or crash with a raw ValidationError) so the caller can decide what "the LLM could not comply" means for that call site (e.g. escalate to a human).

3. **Why does the router take a task type, not a model name, from call sites?**
   Answer: if call sites hardcode model names, changing providers or re-balancing cost/quality later means editing every call site again — exactly the coupling problem this whole module exists to avoid. A task type is a stable, meaningful label ("intent_classification", "diagnosis_drafting") that the router maps to a model *once*, centrally — so swapping Groq's model, adding a new provider, or reacting to a rate limit is a one-line change in the router, not a grep-and-replace across the codebase.

## M3 — Knowledge Layer

1. **Why does pure dense-vector search miss an exact code like "E4"?**
   Answer: embedding models represent meaning, not exact tokens — "E4" has no special semantic weight distinguishing it from surrounding text, so a chunk's embedding doesn't reliably sit close to a query embedding just because they share that exact substring. Postgres full-text search (the keyword half of hybrid search) ranks on exact term matches via `tsvector`/`ts_rank`, so it catches the code directly regardless of semantic similarity.

2. **What does chunk overlap prevent, and what does a very large overlap cost?**
   Answer: it prevents a critical instruction from being split across a chunk boundary so that retrieving only one of the two chunks gives an incomplete (possibly dangerous, e.g. a safety step) instruction. The cost of very large overlap is redundant storage and more near-duplicate chunks competing in search results, diluting the effective set of distinct candidates the hybrid search and reranker have to work with.

3. **Two chunks contradict (v3 manual vs. v4 addendum) — what's the right behavior?**
   Answer: prefer the chunk from the document with the later effective/version date, using document metadata explicitly, not vector-similarity score — similarity score reflects how well a chunk matches the QUERY's wording, not which document is more current. Ideally the conflict itself is also surfaced (e.g. both citations shown, or the older one filtered out by a version-aware query) rather than silently resolved as if there was never a conflict.

## M4 — Agent Orchestration

1. **A caller asks for a diagnosis, the agent calls M3's RAG tool, gets an answer, then — due to a flaky network retry — the SAME diagnose tool call fires twice with the same arguments. What should happen, and why is this different from the booking-tool double-call problem?**
   Answer: running `diagnose` twice with identical arguments is harmless — it's a pure read (RAG search + an LLM call), so firing it again just re-derives the same answer at the cost of a redundant LLM call, with no state corruption. It still deserves a step-cap/cost concern, but not an idempotency key, because idempotency keys exist specifically to protect *side effects* (a DB write that must not happen twice) — a read has no "twice" to protect against, only a wasted call. Booking is different precisely because it writes a row: running it twice without protection creates two bookings for one slot, a real-world error (double-booked technician), not just wasted compute.

2. **The agent routes to `await_approval` for an emergency dispatch; the human takes 4 minutes to respond and the caller hangs up meanwhile. What does the graph do with that in-flight state, and what breaks if call state only lived in an in-memory Python object instead of being persisted to Postgres at each transition?**
   Answer: the graph's job is just to stop advancing past `await_approval` until a decision is recorded — the caller hanging up doesn't resolve that decision, so the call sits in a well-defined "awaiting approval, caller disconnected" state in the DB, which the operator dashboard can still show and act on (approve/deny after the fact, trigger a callback, etc.) rather than the state simply vanishing. If state only lived in memory, the call's entire context (what was diagnosed, what emergency was proposed, who the customer is) disappears the moment that Python process is GC'd, restarted, or just outlives the caller's WebSocket connection — the human approver would be looking at a decision with no context, or the decision would have nothing left to apply itself to. Persisting at each transition makes the call resumable by a *different* process entirely, not just tolerant of a slow human.

3. **Where does the step cap belong — total graph node visits, LLM call count, or side-effecting tool call count — and why might a cap on only one of those three still let a costly or dangerous loop through?**
   Answer: these three caps defend against different failure modes, not the same one. A node-visit cap bounds the DEPTH of the graph's traversal but can be gamed by a node that loops internally without creating a new "visit" in the graph's own accounting. An LLM-call cap bounds COST (every call burns tokens/money) but says nothing about how many of those calls were booking attempts versus harmless diagnose calls. A side-effecting-tool-call cap bounds DANGER (how many real-world actions can happen in one call) but a model that's merely chatty — re-diagnosing, re-quoting, never booking — blows through cost with zero side effects and would sail under a side-effect-only cap. All three need their own explicit limit: a shared "step cap" that only tracks one dimension lets the other two run unbounded.

---
*(Append the next module's deferred questions below as they come up.)*
