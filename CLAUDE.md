# Dispatch Agent — Voice AI Receptionist for an IT/Software Consultancy

Production-grade portfolio project. A voice AI agent answers calls for an IT and software development consultancy: it has a multi-turn intake conversation to understand the caller, answers general questions (RAG over company docs), books free discovery calls, logs existing-client support tickets, quotes billable support work from a price book, and routes high-impact actions (critical-outage escalation, discounts) to a human approval gate. (Originally scoped for HVAC/plumbing dispatch — see docs/adr/0022 for the persona pivot. Internal naming — `Technician`, `Job`, `diagnose`, `PriceBookItem` — was deliberately left unchanged; it maps cleanly onto "specialist," "ticket/engagement," "triage," and "support-hour SKU" and renaming it would be pure churn with no behavioral value.)

**Business problem:** small service businesses miss calls outside office hours, and a missed call is either a lost new-client deal or a delayed response to an existing client's outage.

## Working rules (mandatory)
1. **Teach first, then build.** Every module follows the `module-loop` skill: Concept & trade-offs → 2–3 check questions → small tickets → staff PR review (`staff-review` skill). Never skip ahead or write a module's code before its concept step is done and the user has answered.
2. **Pair-program, don't dump.** Build file by file, explaining *why* each piece is structured that way. Prefer the user writing code with guidance whenever they want to.
3. **No toy code.** No hardcoded mocks, no "hello world". Typed, tested, error-handled, documented.
4. **Hard constraints:** $0 budget (free tiers + OSS only) and a **low-spec Windows PC (no GPU)**. Do not suggest local LLMs, local Docker stacks, or anything that needs a GPU or much RAM. Heavy work goes to free cloud tiers or the browser. Docker images are built in GitHub Actions.
5. **Every significant decision gets an ADR** (`adr` skill → `docs/adr/`).

## Stack
| Concern | Choice | Upgrade path |
|---|---|---|
| Voice | Browser Web Speech API (STT + TTS) | Deepgram / Cartesia / LiveKit |
| Transport | WebSocket (FastAPI) | WebRTC |
| LLM | Groq free tier → Gemini free fallback, behind our gateway (optional: paid OpenAI, opt-in via env var, tried first when set — docs/adr/0023) | Claude Haiku/Sonnet 5.5 |
| Embeddings / rerank | Gemini or Jina free embeddings; Cohere trial rerank (optional) | Voyage / Cohere |
| DB | Neon/Supabase Postgres + pgvector + `tsvector` FTS, RLS for tenants | — |
| Cache / rate limit | Upstash Redis | — |
| Agent graph | LangGraph | — |
| Backend | Python 3.12, uv, FastAPI, Pydantic v2, SQLAlchemy 2 async, Alembic | — |
| Tracing | Langfuse Cloud (free) | self-host |
| Frontend | Vite + React (call screen + operator dashboard) | — |
| CI | GitHub Actions: ruff, mypy, pytest, eval gate, docker build | — |

## Repo layout (target)
```
src/dispatch/
  api/            # FastAPI routers, WebSocket handlers, dependencies
  agents/         # LangGraph graphs, nodes, state
  llm/            # provider gateway, routing, prompts registry, budgets
  rag/            # ingestion, chunking, hybrid retrieval, rerank, citations
  tools/          # agent tools with strict Pydantic contracts
  memory/         # thread state, long-term customer memory, summarization
  guardrails/     # input/output validation, injection, PII, rate limits
  db/             # models, session, repositories, migrations (alembic/)
  observability/  # logging, tracing, cost tracking
  config.py       # pydantic-settings
tests/            # unit/, integration/, evals/
web/              # Vite + React frontend
docs/adr/         # Architecture Decision Records
data/fixtures/    # versioned seed data (price book, technicians); data/raw is gitignored
```

## Commands
- Install: `uv sync`
- Run API: `uv run uvicorn dispatch.api.main:app --reload`
- Tests: `uv run pytest`
- Lint/format: `uv run ruff check . && uv run ruff format .`
- Types: `uv run mypy src`
- Migrations: `uv run alembic upgrade head`

## Engineering standards
- Full type hints; `mypy --strict` on `src/`.
- Async I/O end to end; no blocking calls in request paths.
- Pydantic models at every boundary (API, tool I/O, LLM structured output).
- **Every DB row has `tenant_id`**; isolation is enforced by Postgres RLS, not just app code.
- Side-effecting tools (bookings, approvals) take an **idempotency key**.
- External calls: timeouts + retries with exponential backoff + jitter; circuit breaker on LLM providers.
- Agent loops have step caps; no unbounded recursion.
- Secrets only via environment / `.env` (gitignored); `.env.example` documents every variable.
- Structured JSON logs carrying `request_id`, `tenant_id`, `call_id`; never log raw PII.
- Prompts are versioned files, not inline strings.
- Tests are required for every ticket; LLM calls are recorded or stubbed at the provider-interface boundary in unit tests, and evals hit real providers.

## Module status
| # | Module | Status |
|---|---|---|
| M0 | Foundation (layout, config, logging, CI, Dockerfile) | ✅ Done |
| M1 | Backend & DB (FastAPI, schema, RLS, migrations) | ✅ Done |
| M2 | LLM gateway (routing, structured output, fallback, budgets) | ✅ Done |
| M3 | Knowledge layer (ingestion, hybrid search, rerank, citations) | ✅ Done |
| M4 | Agent orchestration (LangGraph, tools, idempotency, HITL) | ✅ Done |
| M5 | Real-time voice (WebSocket, streaming, barge-in, latency) | ✅ Done |
| M6 | Memory & context (thread, long-term, summarization) | ✅ Done |
| M7 | Guardrails & security (injection, PII, least privilege) | ✅ Done |
| M8 | Evals & observability (Langfuse, eval suites, CI gate) | ✅ Done |
| M9 | Ship (dashboard, deploy, README, diagram, demo video) | 🔵 |

Statuses: ⬜ not started · 🟡 Concept · 🟠 Questions · 🔵 Building · 🟣 Review · ✅ Done
