"""Ingestion: raw document text -> chunked, embedded Chunk rows.

Takes an already-open, tenant-scoped `AsyncSession` (see
`dispatch.db.tenant.tenant_session`) rather than opening its own — this
module is business logic, not a transaction boundary; the caller decides
the transaction's scope, same convention as the rest of this codebase.
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from dispatch.db.models import Chunk, Document
from dispatch.llm.resilience import build_retrying
from dispatch.llm.types import ProviderUnavailableError
from dispatch.rag.chunking import chunk_text
from dispatch.rag.embeddings import EmbeddingProvider


async def ingest_document(
    session: AsyncSession,
    embedding_provider: EmbeddingProvider,
    *,
    tenant_id: uuid.UUID,
    title: str,
    doc_type: str,
    version: str,
    effective_date: date,
    raw_text: str,
    equipment_type: str | None = None,
    source_url: str | None = None,
    max_tokens_per_chunk: int = 300,
    overlap_tokens: int = 50,
) -> Document:
    """Chunk `raw_text`, embed every chunk (batched), and persist the
    Document + Chunk rows. Does not commit — that's the caller's
    transaction to close, same as every other write in this codebase.
    """
    document = Document(
        tenant_id=tenant_id,
        title=title,
        doc_type=doc_type,
        equipment_type=equipment_type,
        source_url=source_url,
        version=version,
        effective_date=effective_date,
    )
    session.add(document)
    await session.flush()  # assigns document.id before chunks reference it

    text_chunks = chunk_text(
        raw_text, max_tokens=max_tokens_per_chunk, overlap_tokens=overlap_tokens
    )
    if not text_chunks:
        return document

    # Embedding is the one step that hits a real, rate-limited external
    # API — retried with backoff (resilience.py), same policy M2 uses for
    # chat completions. A chunk row still gets created even if embedding
    # ultimately fails (embedding=None) — see Chunk's own docstring: a
    # document partway through ingestion stays full-text searchable
    # rather than entirely broken.
    #
    # Catches ONLY ProviderUnavailableError — the one exception type that
    # actually means "the provider failed, degrade gracefully" (see
    # dispatch.llm.providers._http). A bare `except Exception` here would
    # ALSO silently swallow a genuine programming bug (e.g. an
    # AttributeError from a future code defect in embed_batch), making it
    # look identical to normal graceful degradation instead of failing
    # loudly in tests/CI where it belongs.
    try:
        embeddings: list[list[float]] | None = None
        async for attempt in build_retrying(max_attempts=3):
            with attempt:
                embeddings = await embedding_provider.embed_batch([c.content for c in text_chunks])
    except ProviderUnavailableError:
        embeddings = None

    for i, text_chunk in enumerate(text_chunks):
        chunk_embedding = embeddings[i] if embeddings is not None else None
        session.add(
            Chunk(
                tenant_id=tenant_id,
                document_id=document.id,
                chunk_index=text_chunk.index,
                content=text_chunk.content,
                token_count=text_chunk.token_count,
                embedding=chunk_embedding,
            )
        )

    await session.flush()
    return document
