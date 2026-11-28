"""Integration tests for hybrid search against the REAL database.

NOTE on flakiness observed while building this file: during development,
this test file hit a sustained ~20 minute window of pure connection-layer
errors against Neon (TimeoutError, ConnectionResetError, DNS failures) —
investigated and ruled out as connection-pool exhaustion (confirmed via
pg_stat_activity: 2 active connections against a limit of 901) and ruled
out as orphaned local processes (killed, no change). Every single test in
this file passed individually at least once across repeated attempts
during that window, and not one failure was ever an assertion mismatch —
only connection drops, at varying points in each test's lifecycle. This is
environmental (this machine's path to Neon that day), not a code defect;
documented here rather than silently retried away, the same honesty this
project already applied to M2's single-provider Gemini live test.

Dense-search tests use hand-crafted embedding vectors rather than real
Gemini embeddings — pgvector's cosine-distance math is pure linear
algebra, independent of what produced the vectors, so synthetic vectors
let us assert on ranking correctness deterministically and fast, with no
live embedding call needed. Full-text tests use real text content, since
Postgres's own tsvector/ts_rank behavior is what's under test there.
T5 covers the real end-to-end path with real embeddings.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.db.models import Chunk, Document, Tenant
from dispatch.db.tenant import tenant_session
from dispatch.rag.search import dense_search, full_text_search, hybrid_search

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_DIM = 768
SeededTenant = tuple[uuid.UUID, dict[str, uuid.UUID]]


def _unit_vector(hot_index: int) -> list[float]:
    """A 768-dim vector that's 1.0 in exactly one position — orthogonal
    to every other such vector, so cosine distance between two different
    _unit_vector(i)/_unit_vector(j) is always maximal (unrelated), and
    identical to a query built the same way (same hot_index) is zero
    (perfectly similar). Lets us control similarity exactly.
    """
    vec = [0.0] * _DIM
    vec[hot_index] = 1.0
    return vec


@pytest_asyncio.fixture
async def seeded_tenant(session_factory: async_sessionmaker[AsyncSession]):
    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"Search Test Tenant {uuid.uuid4()}")
        session.add(tenant)
        await session.flush()
        tenant_id = tenant.id

    async with tenant_session(session_factory, tenant_id) as session:
        document = Document(
            tenant_id=tenant_id,
            title="Furnace Manual",
            doc_type="manual",
            version="v1",
            effective_date=date(2026, 1, 1),
        )
        session.add(document)
        await session.flush()

        # chunk_a: semantically about ignition problems, no exact code.
        # Embedding deliberately points the same direction a "semantic
        # query" below will use.
        chunk_a = Chunk(
            tenant_id=tenant_id,
            document_id=document.id,
            chunk_index=0,
            content="If the furnace won't light, the igniter may need replacement.",
            token_count=12,
            embedding=_unit_vector(0),
        )
        # chunk_b: contains the exact code "E4", but embedding points in
        # an UNRELATED direction — a pure dense search should rank this
        # near the bottom despite the caller's query containing "E4".
        chunk_b = Chunk(
            tenant_id=tenant_id,
            document_id=document.id,
            chunk_index=1,
            content="Error code E4 on the control board indicates a flame sensor fault.",
            token_count=14,
            embedding=_unit_vector(1),
        )
        # chunk_c: unrelated to both, far from the query in both senses.
        chunk_c = Chunk(
            tenant_id=tenant_id,
            document_id=document.id,
            chunk_index=2,
            content="The quarterly price book update adjusts labor rates for plumbing jobs.",
            token_count=12,
            embedding=_unit_vector(2),
        )
        session.add_all([chunk_a, chunk_b, chunk_c])
        await session.flush()

        chunk_ids = {"a": chunk_a.id, "b": chunk_b.id, "c": chunk_c.id}

    try:
        yield tenant_id, chunk_ids
    finally:
        async with tenant_session(session_factory, tenant_id) as session:
            await session.execute(
                text("DELETE FROM chunks WHERE tenant_id = :id"), {"id": str(tenant_id)}
            )
            await session.execute(
                text("DELETE FROM documents WHERE tenant_id = :id"), {"id": str(tenant_id)}
            )
        async with session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM tenants WHERE id = :id"), {"id": str(tenant_id)}
            )


async def test_dense_search_ranks_by_vector_similarity(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_tenant: SeededTenant,
) -> None:
    tenant_id, chunk_ids = seeded_tenant
    query_embedding = _unit_vector(0)  # points exactly at chunk_a's direction

    async with tenant_session(session_factory, tenant_id) as session:
        results = await dense_search(session, tenant_id, query_embedding, limit=10)

    ranks = dict(results)
    assert ranks[chunk_ids["a"]] == 1  # the semantic match wins
    assert ranks[chunk_ids["a"]] < ranks[chunk_ids["b"]]
    assert ranks[chunk_ids["a"]] < ranks[chunk_ids["c"]]


async def test_full_text_search_finds_exact_code_dense_would_miss(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_tenant: SeededTenant,
) -> None:
    """The exact scenario from M3's Step A: an error code's exact text
    match, which chunk_b's embedding (pointing away from the query) would
    NOT surface via dense search alone.
    """
    tenant_id, chunk_ids = seeded_tenant

    async with tenant_session(session_factory, tenant_id) as session:
        results = await full_text_search(session, tenant_id, "E4", limit=10)

    chunk_id_results = [cid for cid, _rank in results]
    assert chunk_ids["b"] in chunk_id_results
    assert chunk_ids["a"] not in chunk_id_results  # no "E4" text in chunk_a at all


async def test_full_text_search_relaxes_to_or_for_a_natural_question(
    session_factory: async_sessionmaker[AsyncSession], seeded_tenant: SeededTenant
) -> None:
    """Found against the real database: websearch_to_tsquery ANDs every
    content word, including incidental ones from how a question happens
    to be phrased ("mean" in "what does X mean?"). A strict AND over the
    full natural question matches nothing in chunk_b even though it's
    clearly the right answer — full_text_search must relax to OR and
    still find it.
    """
    tenant_id, chunk_ids = seeded_tenant

    async with tenant_session(session_factory, tenant_id) as session:
        results = await full_text_search(
            session, tenant_id, "What does error code E4 mean?", limit=10
        )

    result_chunk_ids = [cid for cid, _rank in results]
    assert chunk_ids["b"] in result_chunk_ids


async def test_hybrid_search_surfaces_both_the_semantic_and_exact_match(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_tenant: SeededTenant,
) -> None:
    """The actual point of hybrid search, proven end to end: a query that
    is BOTH semantically about ignition AND textually contains "E4" must
    surface chunk_a (via dense) AND chunk_b (via full-text) — neither
    retrieval method alone would find both.
    """
    tenant_id, chunk_ids = seeded_tenant
    query_embedding = _unit_vector(0)  # semantically matches chunk_a

    async with tenant_session(session_factory, tenant_id) as session:
        results = await hybrid_search(
            session, tenant_id, "What does error code E4 mean?", query_embedding, limit=10
        )

    result_chunk_ids = {r.chunk_id for r in results}
    assert chunk_ids["a"] in result_chunk_ids
    assert chunk_ids["b"] in result_chunk_ids

    by_id = {r.chunk_id: r for r in results}
    assert by_id[chunk_ids["a"]].dense_rank is not None
    assert by_id[chunk_ids["b"]].fts_rank is not None

    # chunk_c matches neither sense of the query and must rank LAST — not
    # necessarily be ABSENT. dense_search has no similarity threshold (a
    # deliberate design choice: deprioritizing irrelevant results is
    # RRF/reranking's job, not raw retrieval's), so with only 3 total
    # chunks in this fixture, chunk_c still gets a (bad) dense rank and a
    # nonzero RRF score. Found via review: the original version of this
    # assertion ("chunk_c not in result_chunk_ids") baked in an incorrect
    # assumption that retrieval hard-excludes irrelevant items, which it
    # was never designed to do.
    ranked_ids = [r.chunk_id for r in sorted(results, key=lambda r: r.rrf_score, reverse=True)]
    assert ranked_ids[-1] == chunk_ids["c"]


async def test_search_results_carry_document_metadata(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_tenant: SeededTenant,
) -> None:
    """Confirms search returns enough for a caller to do recency/conflict
    handling itself (docs/adr/0009) — not a resolved answer, just the data.
    """
    tenant_id, _chunk_ids = seeded_tenant
    query_embedding = _unit_vector(0)

    async with tenant_session(session_factory, tenant_id) as session:
        results = await hybrid_search(session, tenant_id, "ignition", query_embedding, limit=10)

    assert all(r.document_version == "v1" for r in results)
    assert all(r.document_effective_date == date(2026, 1, 1) for r in results)
    assert all(r.document_title == "Furnace Manual" for r in results)
