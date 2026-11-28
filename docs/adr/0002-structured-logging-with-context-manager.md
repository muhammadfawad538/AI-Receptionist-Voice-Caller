# 0002. Structured JSON logging via a contextvars-based `log_context()` manager

- Status: Accepted
- Date: 2026-11-28
- Module: M0

## Context
Every live call flows through many components (API handler, LLM gateway, tools, DB), and debugging one customer's call requires filtering one call's full timeline out of thousands of interleaved log lines. The app is asyncio-based, so many "calls" interleave on the same OS thread — whatever carries the correlation IDs must follow the async task, not the thread. It must also be very hard to use wrong: forgetting to clear an ID must not be possible on the happy path.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| Thread-local storage | Simple, familiar | Wrong model for asyncio: many concurrent tasks share one OS thread, so one call's IDs leak into another's log lines |
| Explicit ID arguments threaded through every function | Correct, no hidden state | Viral — every function signature in the call path grows three parameters it may not otherwise need |
| `contextvars` + manual `bind_context()`/`reset()` | Correct concurrency model (follows the async task) | Leak-prone: a caller that forgets to reset (especially on an exception path) lets IDs bleed into whatever runs next on that context — confirmed in practice: our own first test using raw `bind_context` leaked `call_id="call-9"` into every later test in the process |
| **`contextvars` wrapped in a `log_context()` context manager** ✅ | Same correct concurrency model, but reset is guaranteed by `try/finally` even when the block raises; impossible to forget | One more layer of indirection over raw `bind_context` |

## Decision
Use `contextvars.ContextVar` for `request_id`/`tenant_id`/`call_id`, but require all callers to go through `log_context(...)` (a `@contextmanager`) rather than calling `bind_context`/`reset` directly. `bind_context` remains as the low-level primitive `log_context` is built on.

PII redaction in the JSON formatter is a narrow, exact-key-name blocklist (`raw_speech`, `transcript`, `phone_number`, `address`, `ssn`) on top-level `extra=` keys. This catches an obvious mistake cheaply; it is explicitly not a general PII scanner — it does not recurse into nested values. Real redaction (recursive, content-aware, covering transcripts and documents) is deferred to M7 (guardrails).

## Consequences
- Positive: correlation IDs can never outlive the block that set them, even across exceptions — verified by a test that raises inside `log_context` and checks the next log line has no leaked ID.
- Positive: M1's FastAPI middleware and M4's call graph get one call each (`with log_context(...):`) instead of remembering to reset.
- Negative: anyone who bypasses `log_context` and calls `bind_context` directly reintroduces the leak risk — this already happened once in our own test code before the review caught it.
- Revisit when: M7 ships real redaction, at which point the exact-key-name blocklist in `logging.py` should be replaced or supplemented, and this ADR superseded.

## Interview talking point
"I used contextvars instead of thread-locals because the app is asyncio-based and many concurrent calls share a thread — thread-locals would have let one caller's IDs leak into another's log lines. But raw contextvars have their own leak risk if you forget to reset, so I wrapped them in a context manager with a try/finally. That wasn't theoretical: my own first test, written before the context manager existed, leaked a call_id into every later test in the same process — which is exactly the production bug this design prevents."
