"""Integration tests for the ingestion pipeline against the REAL database
(Document/Chunk rows, pgvector column, generated tsvector column) — using
a FAKE embedding provider so this doesn't need a live Gemini call. The
live-embeddings end-to-end path is T5's job.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.db.models import Chunk, Document, Tenant
from dispatch.db.tenant import tenant_session
from dispatch.llm.types import ProviderUnavailableError
from dispatch.rag.ingestion import ingest_document

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class FakeEmbeddingProvider:
    name = "fake"

    def __init__(self, *, dimensions: int = 768, fail: bool = False) -> None:
        self._dimensions = dimensions
        self._fail = fail
        self.calls: list[list[str]] = []

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(texts)
        if self._fail:
            # ProviderUnavailableError specifically, not a generic
            # RuntimeError — that's the one exception type
            # ingestion.ingest_document actually treats as "degrade
            # gracefully"; a real provider outage is always this type
            # (see dispatch.llm.providers._http), so simulating it any
            # other way wouldn't exercise the real contract.
            raise ProviderUnavailableError("fake", "simulated embedding outage")
        return [[0.1] * self._dimensions for _ in texts]


@pytest_asyncio.fixture
async def tenant(session_factory: async_sessionmaker[AsyncSession]):
    async with session_factory() as session, session.begin():
        t = Tenant(name=f"RAG Test Tenant {uuid.uuid4()}")
        session.add(t)
        await session.flush()
        await session.refresh(t)
        tenant_id = t.id
    try:
        yield tenant_id
    finally:
        # Chunks/documents created during the test would FK-block deleting
        # the tenant row — delete them first, within the tenant's own RLS
        # context (FORCE RLS applies even to this cleanup; see docs/adr/0003).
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


SAMPLE_TEXT = """Furnace Troubleshooting Guide

If your furnace is making a clicking noise but not igniting, check the
following in order: first, verify the thermostat is set to heat and the
temperature is above room temperature. Second, check that the furnace
filter is not severely clogged, which can trigger a safety shutoff.

If clicking continues without ignition after these checks, the igniter
itself may have failed and requires professional replacement. Do not
attempt to bypass the safety igniter — this is a gas safety hazard.

Error code E4 on the control board indicates a flame sensor fault."""


async def test_ingest_document_creates_document_and_chunks(
    session_factory: async_sessionmaker[AsyncSession], tenant: uuid.UUID
) -> None:
    embedder = FakeEmbeddingProvider()

    async with tenant_session(session_factory, tenant) as session:
        document = await ingest_document(
            session,
            embedder,
            tenant_id=tenant,
            title="Furnace Troubleshooting Guide",
            doc_type="troubleshooting_guide",
            version="v1",
            effective_date=date(2026, 1, 1),
            raw_text=SAMPLE_TEXT,
            max_tokens_per_chunk=60,
            overlap_tokens=15,
        )
        document_id = document.id

    async with tenant_session(session_factory, tenant) as session:
        chunks = (
            (
                await session.execute(
                    select(Chunk)
                    .where(Chunk.document_id == document_id)
                    .order_by(Chunk.chunk_index)
                )
            )
            .scalars()
            .all()
        )

    assert len(chunks) > 1  # the sample text is long enough to need multiple chunks
    assert all(c.embedding is not None for c in chunks)
    assert all(len(c.embedding) == 768 for c in chunks)
    # The exact content this test cares about must actually be retrievable
    # by the full-text side later — confirm it survived chunking intact.
    assert any("E4" in c.content for c in chunks)


async def test_ingest_document_degrades_gracefully_when_embedding_fails(
    session_factory: async_sessionmaker[AsyncSession], tenant: uuid.UUID
) -> None:
    """The exact guarantee from Chunk's docstring: an embedding outage
    must not prevent chunks from being created at all — they just have no
    embedding yet, and stay full-text searchable.
    """
    embedder = FakeEmbeddingProvider(fail=True)

    async with tenant_session(session_factory, tenant) as session:
        document = await ingest_document(
            session,
            embedder,
            tenant_id=tenant,
            title="Degraded Ingestion Test Doc",
            doc_type="troubleshooting_guide",
            version="v1",
            effective_date=date(2026, 1, 1),
            raw_text=SAMPLE_TEXT,
            max_tokens_per_chunk=60,
            overlap_tokens=15,
        )
        document_id = document.id

    async with tenant_session(session_factory, tenant) as session:
        chunks = (
            (await session.execute(select(Chunk).where(Chunk.document_id == document_id)))
            .scalars()
            .all()
        )

    assert len(chunks) > 1
    assert all(c.embedding is None for c in chunks)
    assert all(c.content for c in chunks)  # text content still there


async def test_ingested_document_is_tenant_isolated(
    session_factory: async_sessionmaker[AsyncSession], tenant: uuid.UUID
) -> None:
    """Reuses M1's core guarantee: a document ingested for one tenant must
    not be visible from another tenant's context.
    """
    embedder = FakeEmbeddingProvider()

    async with session_factory() as session, session.begin():
        other_tenant = Tenant(name=f"Other RAG Tenant {uuid.uuid4()}")
        session.add(other_tenant)
        await session.flush()
        other_tenant_id = other_tenant.id

    try:
        async with tenant_session(session_factory, tenant) as session:
            document = await ingest_document(
                session,
                embedder,
                tenant_id=tenant,
                title="Tenant-Isolated Doc",
                doc_type="manual",
                version="v1",
                effective_date=date(2026, 1, 1),
                raw_text="Some manual content for isolation testing.",
            )
            document_id = document.id

        async with tenant_session(session_factory, other_tenant_id) as session:
            found = await session.get(Document, document_id)
            assert found is None
    finally:
        async with session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM tenants WHERE id = :id"), {"id": str(other_tenant_id)}
            )
