"""Hybrid search: dense (pgvector cosine similarity) + full-text
(Postgres `tsvector`/`ts_rank_cd`), fused with Reciprocal Rank Fusion
(RRF). See docs/adr/0009's Step A for why neither retrieval method alone
is sufficient (semantic paraphrase vs. exact code/model-number matches).

This module returns CANDIDATES with enough document metadata (version,
effective_date) for a caller to make a recency/conflict decision — it
deliberately does NOT resolve conflicting documents itself. Search's job
is "find what's relevant"; deciding what to trust when two chunks
disagree belongs to the caller (the reranker or the answer-generation
step), which has the full picture of what's being asked.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from dispatch.db.models import Chunk, Document

# The standard constant from the original Reciprocal Rank Fusion paper
# (Cormack et al.) — large enough that rank 1 vs. rank 2 in one list isn't
# wildly more valuable than appearing at all in the OTHER list too.
_RRF_K = 60


@dataclass(frozen=True)
class SearchResult:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    content: str
    document_title: str
    document_version: str
    document_effective_date: date
    rrf_score: float
    dense_rank: int | None
    fts_rank: int | None


async def dense_search(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    query_embedding: list[float],
    *,
    limit: int = 20,
) -> list[tuple[uuid.UUID, int]]:
    """Returns `[(chunk_id, rank)]` ordered by cosine distance ascending
    (rank 1 = most similar). Chunks with no embedding yet (see T2's
    graceful-degradation path) are excluded — they have nothing to
    compare against, not a tie for last place.
    """
    stmt = (
        select(Chunk.id)
        .where(Chunk.tenant_id == tenant_id, Chunk.embedding.is_not(None))
        .order_by(Chunk.embedding.cosine_distance(query_embedding))
        .limit(limit)
    )
    chunk_ids = (await session.execute(stmt)).scalars().all()
    return [(chunk_id, rank) for rank, chunk_id in enumerate(chunk_ids, start=1)]


async def _search_with_tsquery(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    tsquery: ColumnElement[object],
    limit: int,
) -> list[uuid.UUID]:
    stmt = (
        select(Chunk.id)
        .where(Chunk.tenant_id == tenant_id, Chunk.content_tsv.op("@@")(tsquery))
        .order_by(func.ts_rank_cd(Chunk.content_tsv, tsquery).desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def full_text_search(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    query_text: str,
    *,
    limit: int = 20,
) -> list[tuple[uuid.UUID, int]]:
    """Returns `[(chunk_id, rank)]` ordered by `ts_rank_cd` descending.

    `websearch_to_tsquery` (not `plainto_tsquery`): handles quoted
    phrases and `-exclusions` the way a search box is expected to. BUT —
    found against the real database, not assumed — it ANDs every
    non-stopword term together by default, including incidental words
    from how a question happens to be phrased (e.g. "mean" in "what does
    X mean?"). That's too strict for THIS product: callers speak full
    natural-language questions, not keyword-search-box fragments, and a
    real document can easily lack one incidental word from the question
    while still being exactly the right answer. If the strict AND query
    matches nothing, we relax it to OR across the same parsed terms —
    reusing Postgres's own stopword/punctuation handling for that
    relaxation rather than re-implementing tokenization ourselves.
    """
    strict_tsquery = func.websearch_to_tsquery("english", query_text)
    chunk_ids = await _search_with_tsquery(session, tenant_id, strict_tsquery, limit)

    if not chunk_ids:
        relaxed_tsquery = func.to_tsquery(
            "english",
            func.replace(func.cast(strict_tsquery, String), " & ", " | "),
        )
        chunk_ids = await _search_with_tsquery(session, tenant_id, relaxed_tsquery, limit)

    return [(chunk_id, rank) for rank, chunk_id in enumerate(chunk_ids, start=1)]


async def hybrid_search(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    query_text: str,
    query_embedding: list[float],
    *,
    limit: int = 10,
    candidate_limit: int = 20,
) -> list[SearchResult]:
    """Runs both searches, fuses with RRF, and returns the top `limit`
    results with full document metadata attached.
    """
    dense_results = await dense_search(session, tenant_id, query_embedding, limit=candidate_limit)
    fts_results = await full_text_search(session, tenant_id, query_text, limit=candidate_limit)

    dense_ranks = dict(dense_results)
    fts_ranks = dict(fts_results)
    all_chunk_ids = set(dense_ranks) | set(fts_ranks)

    scores: dict[uuid.UUID, float] = {}
    for chunk_id in all_chunk_ids:
        score = 0.0
        if chunk_id in dense_ranks:
            score += 1.0 / (_RRF_K + dense_ranks[chunk_id])
        if chunk_id in fts_ranks:
            score += 1.0 / (_RRF_K + fts_ranks[chunk_id])
        scores[chunk_id] = score

    top_chunk_ids = sorted(scores, key=lambda cid: scores[cid], reverse=True)[:limit]
    if not top_chunk_ids:
        return []

    rows = (
        await session.execute(
            select(Chunk, Document)
            .join(Document, Chunk.document_id == Document.id)
            .where(Chunk.id.in_(top_chunk_ids))
        )
    ).all()
    by_chunk_id = {chunk.id: (chunk, document) for chunk, document in rows}

    results: list[SearchResult] = []
    for chunk_id in top_chunk_ids:
        chunk, document = by_chunk_id[chunk_id]
        results.append(
            SearchResult(
                chunk_id=chunk.id,
                document_id=document.id,
                content=chunk.content,
                document_title=document.title,
                document_version=document.version,
                document_effective_date=document.effective_date,
                rrf_score=scores[chunk_id],
                dense_rank=dense_ranks.get(chunk_id),
                fts_rank=fts_ranks.get(chunk_id),
            )
        )
    return results
