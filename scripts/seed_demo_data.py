"""One-off operational script: seed a minimal, REAL demo dataset into an
EXISTING tenant so a human can run the whole pipeline — call screen
(web/call.html) -> intake -> diagnose (RAG) / quote -> check availability
-> emergency approval -> dashboard -> booking -> through the real UI, not
a test fixture. Nothing else persists this data: every integration test
creates and tears down its own throwaway rows instead (see
tests/integration/test_agent_intake.py and test_agent_e2e.py for the
automated equivalent of what this lets you click through by hand).

Seeds the IT/software-consulting receptionist persona (docs/adr/0022),
not the original HVAC dispatch demo — no property/customer is created,
since an IT client has no physical service address (`Job.property_id`
is nullable specifically for this).

Run (after creating an operator for this tenant with
scripts/create_operator.py — use the SAME tenant, or this data won't show
up in that operator's dashboard):

    uv run python scripts/seed_demo_data.py --tenant-id <uuid>
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from dispatch.config import get_settings
from dispatch.db.models import AvailabilitySlot, Document, PriceBookItem, Technician
from dispatch.db.session import create_engine, create_session_factory
from dispatch.db.tenant import tenant_session
from dispatch.rag.embeddings import GeminiEmbeddingProvider
from dispatch.rag.ingestion import ingest_document

_DOCUMENT_PATH = (
    Path(__file__).resolve().parent.parent / "data/fixtures/documents/it_company_faq.txt"
)
_DISCOVERY_CALL_LINE = (
    "I'd like to book a free discovery call to talk about building a new mobile app "
    "for my small business — any time tomorrow works for me."
)
_SUPPORT_TICKET_LINE = (
    "I'm an existing client and the app you built for us has started throwing errors "
    "for our users since this morning."
)
_EMERGENCY_LINE = "Our live production site is completely down for all our users right now."
_GENERAL_INQUIRY_LINE = "Hi, what kind of services does your company offer?"


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant-id", required=True, type=uuid.UUID)
    args = parser.parse_args()

    settings = get_settings()
    if settings.app_database_url is None:
        raise SystemExit("APP_DATABASE_URL is not set — see .env.example.")
    if settings.gemini_api_key is None:
        raise SystemExit("GEMINI_API_KEY is not set — needed to embed the demo document.")

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    embedder = GeminiEmbeddingProvider(api_key=settings.gemini_api_key.get_secret_value())

    try:
        async with tenant_session(factory, args.tenant_id) as session:
            # Idempotent on the one-off rows (price item, technician,
            # document) — this script gets re-run to top up availability
            # slots (see below) without piling up duplicate technicians/
            # price items/re-ingested FAQ chunks every time.
            existing_price_item = (
                await session.execute(
                    select(PriceBookItem).where(
                        PriceBookItem.tenant_id == args.tenant_id,
                        PriceBookItem.sku == "SUPPORT-HOUR",
                    )
                )
            ).scalar_one_or_none()
            if existing_price_item is None:
                session.add(
                    PriceBookItem(
                        tenant_id=args.tenant_id,
                        sku="SUPPORT-HOUR",
                        description="One hour of existing-client technical support",
                        unit_price=Decimal("150.00"),
                    )
                )

            technician = (
                (
                    await session.execute(
                        select(Technician).where(
                            Technician.tenant_id == args.tenant_id,
                            Technician.full_name == "Demo Specialist",
                        )
                    )
                )
                .scalars()
                .first()
            )
            if technician is None:
                technician = Technician(
                    tenant_id=args.tenant_id,
                    full_name="Demo Specialist",
                    skills=["support"],
                    service_zones=["remote"],
                )
                session.add(technician)
                await session.flush()

            # Several slots, not one — a single slot gets consumed by the
            # FIRST successful booking a demo/interview call makes, after
            # which every later call (including this same scenario tried
            # again) correctly reports "no availability" since there
            # really is none left. Spread across the next few days so
            # re-running this script later still adds slots that don't
            # immediately collide with whatever's already booked.
            now = datetime.now(UTC)
            for day_offset in range(1, 8):
                for hour in (10, 14):
                    starts_at = now + timedelta(days=day_offset, hours=hour)
                    session.add(
                        AvailabilitySlot(
                            tenant_id=args.tenant_id,
                            technician_id=technician.id,
                            starts_at=starts_at,
                            ends_at=starts_at + timedelta(hours=1),
                        )
                    )

            existing_doc = (
                await session.execute(
                    select(Document).where(
                        Document.tenant_id == args.tenant_id,
                        Document.title == "Company Services FAQ",
                    )
                )
            ).scalar_one_or_none()
            if existing_doc is None:
                await ingest_document(
                    session,
                    embedder,
                    tenant_id=args.tenant_id,
                    title="Company Services FAQ",
                    doc_type="faq",
                    version="1",
                    effective_date=date.today(),
                    raw_text=_DOCUMENT_PATH.read_text(encoding="utf-8"),
                )

        print(f"Seeded demo data for tenant {args.tenant_id}.")
        print("No property_id is needed for this persona — leave that field blank on call.html.")
        print()
        print("Things to say, by scenario:")
        print(f'  General inquiry:  "{_GENERAL_INQUIRY_LINE}"')
        print(f'  Discovery call:    "{_DISCOVERY_CALL_LINE}"')
        print(f'  Support ticket:    "{_SUPPORT_TICKET_LINE}"')
        print(f'  Emergency (check "This is an emergency" first): "{_EMERGENCY_LINE}"')
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
