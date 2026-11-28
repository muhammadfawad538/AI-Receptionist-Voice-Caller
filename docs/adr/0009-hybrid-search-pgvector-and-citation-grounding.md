# 0009. Hybrid search on pgvector, LLM reranking, and enforced citations

- Status: Accepted
- Date: 2026-11-28
- Module: M3

## Context
The agent needs to ground its answers in real equipment manuals and troubleshooting guides, not model-trained knowledge — wrong HVAC/plumbing advice is a safety issue, not just a quality problem. Retrieval must handle both semantic queries ("won't light") and exact-code queries ("E4", a model number), and must let a human verify any claim via a citation. Confirmed live before deciding: pgvector 0.8.7 works on our existing Neon Postgres, and Gemini currently offers exactly one embedding model (`gemini-embedding-001`), defaulting to 3072 dimensions but able to produce 768 on request.

## Options considered
| Concern | Option | Pros | Cons |
|---|---|---|---|
| Vector store | Dedicated vector DB (Qdrant/Weaviate) | Built for huge scale | Another service; we already have Postgres with RLS/tenant isolation built in M1 |
| Vector store | **pgvector on existing Neon Postgres** ✅ | One DB for relational + vector + full-text; vector search joins directly against tenant/document metadata in SQL | Scales less far at very large (multi-million-vector) scale — irrelevant here |
| Embedding dimension | Default 3072 | No extra config | Too large to index comfortably with pgvector's HNSW limits |
| Embedding dimension | **768 (requested via `outputDimensionality`)** ✅ | Fits comfortably within indexing limits; confirmed working live | Somewhat lower representational capacity than full 3072 |
| Retrieval | Dense-only | Simple | Misses exact codes/model numbers (confirmed reasoning: embeddings represent meaning, not exact tokens) |
| Retrieval | **Hybrid: pgvector dense + Postgres full-text (`tsvector`/`ts_rank`), fused via RRF** ✅ | Catches both semantic and exact-term queries | More moving parts than one retrieval path |
| Reranking | None | Simplest | Visibly worse top-result quality; an easy gap for an interviewer to probe |
| Reranking | Hosted reranker API (Cohere) | High quality | Another paid service |
| Reranking | **LLM-based reranking via M2's Gateway** ✅ | Free, reuses existing infra (retry/circuit-breaker/fallback apply for free) | Slower/less precise than a dedicated reranker model — acceptable trade at this scale |
| Grounding | Prompt instruction to cite sources | No schema work | A model can ignore a prompt instruction |
| Grounding | **Citations enforced via Pydantic structured output (M2)** ✅ | A response with no citation fails validation and repair-retries, same mechanism as every other structured output in this project | None significant |

## Decision
Documents and chunks live in Postgres, tenant-scoped with RLS (same pattern as every table since M1). Chunks carry a `vector(768)` column (HNSW index) populated via Gemini's `gemini-embedding-001` requesting 768 dimensions, and a generated `tsvector` column (GIN index) for full-text search. Retrieval runs both searches and fuses results with Reciprocal Rank Fusion, then reranks the top candidates with an LLM call through M2's Gateway. Every grounded answer's schema requires a non-empty `citations` field.

## Consequences
- Positive: one database holds relational, vector and full-text data with tenant isolation already enforced by the same RLS policies as everything else.
- Positive: citation grounding is enforced the same way as every other structured-output guarantee in this project — no separate mechanism to maintain.
- Negative: reduced embedding dimensionality (768 vs. 3072) trades some retrieval precision for indexability — revisit if retrieval quality evals (M8) show this mattering.
- Negative: no provider fallback for embeddings (only one free embedding model exists right now) — a Gemini embedding outage degrades ingestion/retrieval with no automatic recovery, unlike M2's chat completions.
- Revisit when: a second free (or budgeted) embedding provider becomes practical, to give embeddings the same fallback resilience chat completions already have.

## Interview talking point
"I checked pgvector's actual indexing limits against the embedding model's real output dimensionality before picking a vector size, rather than assuming the default was fine — the default 3072-dim output doesn't index comfortably, so I requested 768 dimensions instead, which I verified actually works against the live API. Citations aren't a prompt instruction a model can ignore; they're enforced through the same Pydantic validation and repair-retry loop as every other structured output in this project, so a response with no grounding simply fails validation."
