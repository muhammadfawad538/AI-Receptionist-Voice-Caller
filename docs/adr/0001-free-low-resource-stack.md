# 0001. Free, low-resource stack with pluggable providers

- Status: Accepted
- Date: 2026-11-28
- Module: M0

## Context
The project must be production-grade and show all core AI-engineering pillars, but the budget is $0 and the dev machine is a low-spec Windows PC with no GPU. Local LLMs, local speech models and a local Docker stack (Postgres, Redis, Langfuse) are too heavy to run. Free-tier limits change over time, so no single provider can be a hard dependency.

## Options considered
| Option | Pros | Cons |
|---|---|---|
| Fully local (Ollama, Whisper, Docker Compose) | Offline, no rate limits | Needs a GPU and RAM; voice latency 2–5s on CPU |
| Paid managed APIs (Claude, Deepgram, LiveKit Cloud) | Best quality and latency | Costs money now |
| **Free cloud tiers + browser speech, behind provider interfaces** | $0, nearly no local load, swap providers by config | Rate limits; browser STT/TTS quality varies; depends on Chrome |

## Decision
Use browser Web Speech API for STT/TTS, Groq (primary) and Gemini (fallback) free tiers for LLMs, free-tier embeddings, Neon/Supabase Postgres with pgvector, Upstash Redis and Langfuse Cloud. Every external provider sits behind a typed interface selected by configuration. Docker images are built in GitHub Actions, not locally.

## Consequences
- Positive: $0 cost, runs on a weak laptop, and provider abstraction is itself a production pattern (fallback, vendor independence).
- Negative: free-tier rate limits force us to build rate-limit handling and caching early. Browser speech has weaker quality than dedicated STT. The demo needs Chrome.
- Revisit when: a budget exists (switch to Claude + Deepgram via config), or free tiers disappear.

## Interview talking point
"I designed the system so every model and infrastructure provider is behind an interface chosen by config. That let me build on free tiers with fallback between Groq and Gemini, and switching to Claude or Deepgram in production is a config change, not a rewrite. The free-tier rate limits pushed me to build proper retry, backoff and circuit-breaking from day one."
