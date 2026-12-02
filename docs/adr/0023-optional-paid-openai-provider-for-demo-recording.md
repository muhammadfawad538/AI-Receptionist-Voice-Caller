# 0023. Optional, opt-in paid OpenAI provider for demo recording

- Status: Accepted
- Date: 2026-12-02
- Module: M9 (Ship — demo recording), M2 (LLM gateway)

## Context

`CLAUDE.md`'s hard constraint #4 is a $0 budget: free tiers + OSS only. That
stack (Groq free tier, falling back to Gemini free tier) is correct for the
project's normal operation and stays unchanged.

It surfaced a real problem while recording a demo video for job
applications: a live multi-turn call makes 2-4 sequential LLM calls per
turn (classify intent, diagnose, quote, phrase response), and under real
free-tier load this showed up as 17-23 second response gaps and an
occasional `AllProvidersExhaustedError` from rate-limiting — both
observed live, not hypothetical. A recording with that much dead air, or
a mid-take provider outage, is a bad first impression for exactly the
audience this project is for.

The user has a paid OpenAI account already. A small, bounded, one-time
spend to record a handful of clean takes is a reasonable, deliberate
exception — the constraint exists to keep the project's *normal* running
cost at $0, not to block a one-off recording session.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| Keep free-only stack, edit out dead air in post | Zero cost, no code change | Still risks a mid-take `AllProvidersExhaustedError`; doesn't fix classification flakiness the free tiers occasionally show |
| Add OpenAI as a third provider, opt-in via env var presence | Lower/more consistent latency and more reliable structured output; same enable-by-presence pattern as Groq/Gemini, so default $0 behavior is untouched; trivial to turn off | First paid dependency in the stack; small real cost while turned on |
| Replace Groq/Gemini with OpenAI permanently | Simplest gateway (one provider) | Violates the $0 budget for every normal run, not just recording — rejected outright |

## Decision

Add `OpenAIProvider` (`src/dispatch/llm/providers/openai.py`) as a third
`LLMProvider`/`StreamingLLMProvider`, sharing its entire implementation
with `GroqProvider` via a new `OpenAICompatibleProvider` base
(`providers/_openai_compatible.py`) — both speak the identical OpenAI
chat-completions wire format, which `groq.py`'s own docstring had already
flagged as the point two such providers would justify extracting shared
code.

Enabled purely by `OPENAI_API_KEY`/`OPENAI_FAST_MODEL` being set, the same
pattern Groq/Gemini already use — no separate feature flag to remember to
flip back. When present, `build_gateway` puts it FIRST in the provider
list, ahead of Groq/Gemini, so it's the primary path (not a fallback that
only matters once the free providers already failed) — the entire point
is to avoid hitting the free tiers' latency/rate-limit behavior at all
during a recording session. Groq/Gemini remain configured as the fallback
chain behind it, unchanged.

## Consequences

**Positive:** a recording session gets materially lower, more consistent
latency and a more reliable structured-output model, with a one-line
`.env` change (set the two vars) and an equally trivial one-line revert
(unset them) back to the normal $0 stack. No existing code path changes
when `OPENAI_API_KEY` is unset — `test_config.py`/`test_llm_factory.py`'s
existing absence-of-provider tests are what would catch a regression here.

**Negative:** real (if small and bounded) spend while the key is set; a
tester who sets it and forgets to unset it would keep paying — mitigated
by the `.env.example` comment calling this out explicitly, not by any
code-level safeguard (a budget cap belongs to a future module if this
ever stops being a manual, occasional toggle).

**Revisit trigger:** if OpenAI ever became the *permanent* default rather
than a recording-session toggle, the $0-budget constraint in `CLAUDE.md`
itself would need to change first, not just this ADR.

## Interview talking point

"My production constraint was genuinely $0 — free-tier Groq and Gemini,
behind a provider-agnostic gateway with circuit breakers and fallback.
When I needed to record a clean demo, the free tiers' real-world latency
and occasional rate-limiting would have shown up as dead air or outright
failures on camera. Rather than fake the behavior or permanently abandon
the budget constraint, I added OpenAI as a third provider behind the same
interface, toggled purely by whether its API key is configured, tried
first only when present. It's a deliberate, scoped, reversible exception
for one use case — not a silent abandonment of the constraint the rest of
the system is built around."
