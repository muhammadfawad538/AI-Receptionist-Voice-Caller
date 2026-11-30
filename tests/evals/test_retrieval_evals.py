"""Retrieval eval suite (M8 T2, docs/adr/0016): recall@k and MRR for
hybrid_search against the SAME real documents and queries M3's own real
end-to-end test (tests/integration/test_rag_end_to_end.py) already
proved work — plus a few more queries grounded in content that's
actually in those documents (never fabricated: every expected answer
below is a direct paraphrase of a real sentence in the fixture files).

This is `recall@k`/MRR for the retrieval STEP only — whether the right
document surfaces at all — not an answer-quality eval. That's T3's job
(trajectory + groundedness), which runs the full graph.

Marked eval, not integration: it costs real Gemini embedding calls and
is meant to run deliberately (locally, or in a separate non-blocking CI
job — T4), not on every `pytest -m "not integration and not eval"` run.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import date, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.config import get_settings
from dispatch.db.models import Tenant
from dispatch.db.tenant import tenant_session
from dispatch.rag.embeddings import GeminiEmbeddingProvider
from dispatch.rag.ingestion import ingest_document
from dispatch.rag.search import hybrid_search

pytestmark = [pytest.mark.eval, pytest.mark.asyncio]

_FIXTURES_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "fixtures" / "documents"
_TOP_K = 5

# (query, a substring of the expected document's title). Every query is a
# real caller-style paraphrase of a sentence that's actually in one of the
# two fixture documents — see each comment for the exact source sentence.
_GOLDEN_SET: list[tuple[str, str]] = [
    # hvac_maintenance_checklist.txt
    (
        "My furnace filter looks dirty and my energy bill went up, could that be related?",
        "hvac",
    ),  # proven in test_rag_end_to_end.py; source: "A dirty filter raises energy costs..."
    (
        "My central air conditioner's coils look dirty and the system seems to run "
        "longer than it used to, is that a problem?",
        "hvac",
    ),  # source: "dirty coils reduce cooling capacity, make the system run longer..."
    (
        "There's water pooling near my furnace, could something be clogged?",
        "hvac",
    ),  # source: "a plugged [condensate] drain can cause water damage..."
    # water_heater_maintenance_guide.txt
    (
        "The hot water coming out of my tap looks rust colored, what could cause that?",
        "water heater",
    ),  # proven in test_rag_end_to_end.py; source: "Rust-colored water... usually means
    # the sacrificial anode has failed..."
    (
        "I'm seeing small white plastic flakes in my hot water, what's going on?",
        "water heater",
    ),  # source: "White plastic particles in the water usually mean the plastic dip
    # tube inside the tank is breaking down."
    (
        "My water heater's pressure relief valve keeps dripping, is that normal?",
        "water heater",
    ),  # source: "A leaking pressure relief valve usually means the valve needs
    # replacing..."
]


@pytest.fixture(scope="session", autouse=True)
def _require_gemini() -> None:
    if get_settings().gemini_api_key is None:
        pytest.skip("GEMINI_API_KEY not configured — needed for real embeddings")


@pytest_asyncio.fixture
async def seeded_eval_tenant(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[uuid.UUID]:
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]

    async with session_factory() as session, session.begin():
        tenant = Tenant(name=f"Eval Retrieval Test Tenant {uuid.uuid4()}")
        session.add(tenant)
        await session.flush()
        tenant_id = tenant.id

    async with tenant_session(session_factory, tenant_id) as session:
        await ingest_document(
            session,
            embedder,
            tenant_id=tenant_id,
            title="HVAC Seasonal Maintenance Checklist",
            doc_type="guide",
            equipment_type="furnace",
            version="2026",
            effective_date=date.today() - timedelta(days=30),
            raw_text=(_FIXTURES_DIR / "hvac_maintenance_checklist.txt").read_text(encoding="utf-8"),
            source_url="https://www.energystar.gov/saveathome/heating-cooling/maintenance-checklist",
        )
        await ingest_document(
            session,
            embedder,
            tenant_id=tenant_id,
            title="Water Heater Maintenance and Troubleshooting Guide",
            doc_type="guide",
            equipment_type="water_heater",
            version="2026",
            effective_date=date.today() - timedelta(days=30),
            raw_text=(_FIXTURES_DIR / "water_heater_maintenance_guide.txt").read_text(
                encoding="utf-8"
            ),
            source_url="https://www.portland.gov/water/water-heater",
        )

    try:
        yield tenant_id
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


async def test_retrieval_recall_and_mrr_against_the_golden_set(
    session_factory: async_sessionmaker[AsyncSession],
    seeded_eval_tenant: uuid.UUID,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Prints recall@5 and MRR to stdout (captured, so `-s` shows it) —
    this is the real baseline T4's CI gate threshold gets derived from,
    not a number picked in advance.
    """
    tenant_id = seeded_eval_tenant
    settings = get_settings()
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())  # type: ignore[union-attr]

    hits = 0
    reciprocal_ranks: list[float] = []

    for query, expected_title_substring in _GOLDEN_SET:
        query_embedding = (await embedder.embed_batch([query]))[0]
        async with tenant_session(session_factory, tenant_id) as session:
            candidates = await hybrid_search(
                session, tenant_id, query, query_embedding, limit=_TOP_K
            )

        rank = next(
            (
                i + 1
                for i, c in enumerate(candidates)
                if expected_title_substring in c.document_title.lower()
            ),
            None,
        )
        if rank is not None:
            hits += 1
            reciprocal_ranks.append(1.0 / rank)
        else:
            reciprocal_ranks.append(0.0)

    recall_at_k = hits / len(_GOLDEN_SET)
    mrr = sum(reciprocal_ranks) / len(reciprocal_ranks)

    with capsys.disabled():
        print(f"\nretrieval eval: recall@{_TOP_K}={recall_at_k:.3f} MRR={mrr:.3f}")

    # Observed baseline, run 3x live against the real stack before this
    # threshold was set: recall@5=1.000, MRR=0.917 every time (retrieval
    # has no LLM sampling in it — embeddings + a deterministic SQL rank
    # — so repeat runs agreed exactly). Allows exactly one of six golden
    # queries to miss before failing; T4's CI gate derives its own
    # threshold from this same real number, not a separate guess.
    assert recall_at_k >= 5 / 6, f"recall@{_TOP_K} fell to {recall_at_k:.3f}"
