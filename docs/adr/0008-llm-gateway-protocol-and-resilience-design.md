# 0008. LLM gateway: Protocol-based providers, structured output, layered resilience

- Status: Accepted
- Date: 2026-11-28
- Module: M2

## Context
Every later module needs to call an LLM, and free-tier providers (Groq, Gemini) publish rate limits that are per-model, per-project, and not fixed in a stable public table — both vendors say to check your own account's current limits ([Groq](https://community.groq.com/t/what-are-the-rate-limits-for-the-groq-api-for-the-free-and-dev-tier-plans/42), [Gemini](https://ai.google.dev/gemini-api/docs/rate-limits)). The system must detect and route around a rate-limited or down provider at runtime, not assume a fixed quota. Call sites also need usable output — a JSON-shaped string with no validation guarantee is not structured output.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| Call each provider's SDK directly at each call site | Simple to start | Switching providers means editing every call site; no shared retry/fallback; exactly the coupling this module exists to remove |
| A heavy framework (LangChain model abstraction, LiteLLM) | Broad provider coverage out of the box | More surface area and opinions than needed for 2-3 providers; harder to explain every line in an interview |
| **A `Protocol`-typed `LLMProvider` interface + a small `Gateway` class we own** ✅ | Exactly the code needed, fully explainable, can swap in LiteLLM later behind the same interface if provider coverage becomes the bottleneck | We write provider adapters ourselves |

| Structured output | Pros | Cons |
|---|---|---|
| Prompt engineering only ("respond in JSON") | Works with any model | No schema guarantee; breaks silently |
| **Provider-native structured output + Pydantic validation + a bounded repair-retry quoting the validation error back to the model** ✅ | Strong guarantee; portable; explicit, typed failure when a model genuinely can't comply | A provider without native structured-output support needs its own text-parsing path |

## Decision
- `LLMProvider` is a `Protocol` (structural typing, no inheritance required) with one async method: generate structured output matching a Pydantic schema from a prompt.
- A `Gateway` composes, as distinct layers: a router (task type → model tier, not call sites naming models directly), per-call retry with exponential backoff + jitter, a per-provider circuit breaker, and an ordered fallback chain across providers.
- Structured output goes through Pydantic validation with a bounded repair-retry: on failure, the exact validation error is fed back to the model; on exhausting retries, the gateway raises a typed exception, never a half-valid object.
- Prompts live in a versioned file-based registry, not inline strings in code — needed for M8's evals to compare prompt versions later.

## Consequences
- Positive: adding a provider or changing which model handles a task type is a one-line change in the router, not a codebase-wide edit.
- Positive: retry, fallback, and circuit-breaking are each testable in isolation with a fake provider, no live network needed for most of the test suite.
- Negative: more moving parts than a single `try/except` around an SDK call — justified by the free-tier constraint being a genuine, current, variable runtime condition, not a hypothetical.
- Revisit when: provider coverage needs grow beyond 2-3 and justify adopting LiteLLM behind the same `LLMProvider` Protocol, rather than writing more adapters by hand.

## Interview talking point
"I designed the LLM gateway around a Protocol interface instead of calling a specific SDK everywhere, so routing, retries, fallback, and structured-output validation live in one place. Free-tier rate limits are enforced per-model and aren't published as a fixed number by either provider, so I treated 'this provider is currently rate-limited' as a runtime condition the gateway detects and routes around — with a circuit breaker so a struggling provider isn't kept hit during its own cooldown window, and a repair-retry loop that feeds the model its own validation error instead of just discarding a bad response."
