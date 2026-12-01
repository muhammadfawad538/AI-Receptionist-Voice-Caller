"""One-off operational script: seed a minimal, REAL demo dataset into an
EXISTING tenant so a human can run the whole pipeline — call screen
(web/call.html) -> diagnose (RAG) -> quote -> check availability ->
emergency approval -> dashboard -> booking -> through the real UI, not a
test fixture. Nothing else persists this data: every integration test
creates and tears down its own throwaway rows instead (see
tests/integration/test_agent_e2e.py for the automated equivalent of what
this lets you click through by hand).

Run (after creating an operator for this tenant with
scripts/create_operator.py — use the SAME tenant, or this data won't show
up in that operator's dashboard):

    uv run python scripts/seed_demo_data.py --tenant-id <uuid>

Prints the property_id to paste into call.html and the line to say that
should semantically match the one manual this ingests.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from dispatch.config import get_settings
from dispatch.db.models import AvailabilitySlot, Customer, PriceBookItem, Property, Technician
from dispatch.db.session import create_engine, create_session_factory
from dispatch.db.tenant import tenant_session
from dispatch.rag.embeddings import GeminiEmbeddingProvider
from dispatch.rag.ingestion import ingest_document

_DOCUMENT_PATH = (
    Path(__file__).resolve().parent.parent
    / "data/fixtures/documents/hvac_maintenance_checklist.txt"
)
_SUGGESTED_QUESTION = "My furnace won't heat the house properly and I'm worried about the burner."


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
            customer = Customer(
                tenant_id=args.tenant_id, phone_number="+15555550123", full_name="Demo Customer"
            )
            session.add(customer)
            await session.flush()  # assigns customer.id before Property's FK reads it

            property_ = Property(
                tenant_id=args.tenant_id,
                customer_id=customer.id,
                address_line1="123 Demo Lane",
                city="Demoville",
                state="CA",
                postal_code="90001",
            )
            session.add(property_)
            await session.flush()
            property_id = property_.id

            session.add(
                PriceBookItem(
                    tenant_id=args.tenant_id,
                    sku="FURN-BURNER-INSPECT",
                    description="Furnace burner and heat exchanger inspection and repair",
                    unit_price=Decimal("450.00"),
                )
            )

            technician = Technician(
                tenant_id=args.tenant_id,
                full_name="Demo Technician",
                skills=["hvac"],
                service_zones=["90001"],
            )
            session.add(technician)
            await session.flush()

            session.add(
                AvailabilitySlot(
                    tenant_id=args.tenant_id,
                    technician_id=technician.id,
                    starts_at=datetime.now(UTC) + timedelta(hours=2),
                    ends_at=datetime.now(UTC) + timedelta(hours=3),
                )
            )

            await ingest_document(
                session,
                embedder,
                tenant_id=args.tenant_id,
                title="HVAC Seasonal Maintenance Checklist",
                doc_type="manual",
                equipment_type="furnace",
                version="1",
                effective_date=date.today(),
                raw_text=_DOCUMENT_PATH.read_text(encoding="utf-8"),
            )

        print(f"Seeded demo data for tenant {args.tenant_id}.")
        print(f"property_id={property_id}")
        print()
        print(f'Say, on the call screen: "{_SUGGESTED_QUESTION}"')
        print('Check "This is an emergency" first - that deterministically routes to the')
        print("approval gate (see docs/adr/0017), independent of anything the LLM decides.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
