"""SQLAlchemy 2.0 ORM models for the dispatcher's schema.

Conventions (see docs/adr/0003):
- Every tenant-owned table inherits `TenantScoped`, which adds `tenant_id`.
  A table with no owning tenant (e.g. a future shared equipment catalog)
  does NOT inherit it — forcing tenant_id onto shared reference data would
  be the wrong model, not an oversight.
- Primary keys are UUIDs, generated in the database (`server_default`), not
  in Python — so a half-written INSERT can't produce a usable row with no
  id, and IDs aren't guessable/sequential.
- `created_at`/`updated_at` on every table: without them, "when did this
  actually happen" debugging questions have no answer after the fact.
- This module intentionally defines tables only. Row-Level Security policies
  are schema objects, not something SQLAlchemy's ORM layer expresses — they
  live in the Alembic migration (T4), applied with raw SQL.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

from pgvector.sqlalchemy import Vector
from sqlalchemy import Computed, DateTime, ForeignKey, Index, Numeric, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Confirmed live against both pgvector (0.8.7 on our Neon instance) and
# Gemini's gemini-embedding-001 (see docs/adr/0009): the model's default
# output is 3072 dimensions, too large to index comfortably with pgvector's
# HNSW limits, so we request this smaller size via the API call instead.
EMBEDDING_DIMENSIONS = 768


class Base(DeclarativeBase):
    """Shared declarative base for every model in this module.

    `type_annotation_map` makes EVERY plain `Mapped[datetime]` column a
    `TIMESTAMPTZ`, not Postgres's default naive `TIMESTAMP WITHOUT TIME
    ZONE` — found live in M4 (docs/adr/0011) when the first code to
    construct explicitly timezone-aware datetimes (`AvailabilitySlot`'s
    `starts_at`/`ends_at`) hit a hard asyncpg error comparing them against
    naive columns. A dispatcher scheduling real technicians across real
    calendars cannot afford an ambiguous "what timezone is this timestamp
    even in" — exactly the failure mode CLAUDE.md's own review checklist
    flags by name.
    """

    type_annotation_map: ClassVar[dict[type, object]] = {datetime: DateTime(timezone=True)}


class TimestampMixin:
    """created_at/updated_at, set by the database — not by application code,
    which could be wrong about the server's clock or skip setting it.
    """

    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class TenantScoped:
    """Mixin for any table that belongs to exactly one tenant.

    `tenant_id` has no ForeignKey here deliberately — it's added per-model
    below alongside that model's own FK target, so every tenant-owned table
    still gets a real `REFERENCES tenants(id)` constraint, not a bare column.
    """

    tenant_id: Mapped[uuid.UUID]


class Tenant(Base, TimestampMixin):
    """A trade business (HVAC/plumbing company) using the dispatcher."""

    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    name: Mapped[str]
    timezone: Mapped[str] = mapped_column(default="UTC")


class User(Base, TimestampMixin, TenantScoped):
    """An operator who logs into the dashboard and approves high-impact
    actions (M4's HITL gate). Not the same as Customer — this is the trade
    business's own staff, not the people who call in.

    `email` is unique GLOBALLY, not just per-tenant (M9): login resolves
    identity from email+password alone, before any tenant context exists to
    scope an RLS-protected query by. That lookup runs in an unscoped session
    (docs/adr/0017) deliberately, which only works if two tenants can't
    collide on the same email. Per-tenant uniqueness alone would make login
    ambiguous the moment a second tenant onboarded a user with that email.
    """

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    email: Mapped[str]
    password_hash: Mapped[str]
    full_name: Mapped[str | None]
    role: Mapped[str] = mapped_column(default="operator")  # operator|admin

    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        Index("ix_users_tenant_id", "tenant_id"),
    )


class Customer(Base, TimestampMixin, TenantScoped):
    """An end customer who calls in. Scoped to the tenant that served them —
    the same phone number calling two different trade businesses is two
    separate Customer rows, because each tenant's CRM data is its own.
    """

    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    phone_number: Mapped[str]
    full_name: Mapped[str | None]

    properties: Mapped[list[Property]] = relationship(back_populates="customer")

    __table_args__ = (
        # A phone number is unique *within* a tenant, not globally — two
        # different trade businesses can each have a customer at the same
        # number, and that must not collide.
        UniqueConstraint("tenant_id", "phone_number", name="uq_customer_tenant_phone"),
        Index("ix_customers_tenant_id", "tenant_id"),
    )


class Property(Base, TimestampMixin, TenantScoped):
    """A service address belonging to a customer."""

    __tablename__ = "properties"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"), nullable=False)
    address_line1: Mapped[str]
    city: Mapped[str]
    state: Mapped[str]
    postal_code: Mapped[str]

    customer: Mapped[Customer] = relationship(back_populates="properties")
    equipment: Mapped[list[Equipment]] = relationship(back_populates="property")

    __table_args__ = (Index("ix_properties_tenant_id", "tenant_id"),)


class Equipment(Base, TimestampMixin, TenantScoped):
    """A piece of equipment (furnace, water heater, ...) at a property.
    Linked to manuals/documents in M3's knowledge layer by `equipment_type`.
    """

    __tablename__ = "equipment"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    property_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("properties.id"), nullable=False)
    equipment_type: Mapped[str]  # e.g. "furnace", "water_heater"
    manufacturer: Mapped[str | None]
    model_number: Mapped[str | None]
    install_year: Mapped[int | None]

    property: Mapped[Property] = relationship(back_populates="equipment")

    __table_args__ = (Index("ix_equipment_tenant_id", "tenant_id"),)


class Technician(Base, TimestampMixin, TenantScoped):
    """A technician who can be dispatched. `skills` and `service_zones` are
    JSONB (small, unstructured, read as a whole, not individually queried/
    indexed) rather than separate join tables — the right call for data this
    shape; if we ever need to query "which techs know skill X" efficiently,
    that's the trigger to normalize it into a join table instead.
    """

    __tablename__ = "technicians"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    full_name: Mapped[str]
    skills: Mapped[list[str]] = mapped_column(JSONB, default=list)
    service_zones: Mapped[list[str]] = mapped_column(JSONB, default=list)
    is_active: Mapped[bool] = mapped_column(default=True)

    __table_args__ = (Index("ix_technicians_tenant_id", "tenant_id"),)


class AvailabilitySlot(Base, TimestampMixin, TenantScoped):
    """A bookable time window for one technician. Booking a slot is an
    idempotent, tenant-scoped operation handled in M4 — this table just
    records the fact of the slot and whether it's taken.
    """

    __tablename__ = "availability_slots"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    technician_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("technicians.id"), nullable=False)
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    is_booked: Mapped[bool] = mapped_column(default=False)

    __table_args__ = (Index("ix_availability_slots_tenant_id", "tenant_id"),)


class PriceBookItem(Base, TimestampMixin, TenantScoped):
    """One line item in a tenant's price book — real business-sensitive data,
    which is exactly the kind of row RLS must never let another tenant read.
    """

    __tablename__ = "price_book_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    sku: Mapped[str]
    description: Mapped[str]
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))

    __table_args__ = (Index("ix_price_book_items_tenant_id", "tenant_id"),)


class Call(Base, TimestampMixin, TenantScoped):
    """One phone call / voice session. `call_turns` holds each utterance;
    this row is the call-level record the agent graph (M4) attaches to.

    `state_snapshot` holds the serialized `CallState` (see
    `dispatch.agents.state`) after its most recent node transition —
    written to OUR OWN tenant-scoped schema rather than relying on
    LangGraph's built-in Postgres checkpointer, so a call's in-flight
    state stays subject to the same RLS/Alembic discipline as every other
    row here (see docs/adr/0010). Nullable because a call that hasn't
    entered the graph yet (or one from before M4 existed) has none.
    """

    __tablename__ = "calls"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customers.id"))
    status: Mapped[str] = mapped_column(default="in_progress")  # in_progress|completed|dropped
    state_snapshot: Mapped[dict[str, object] | None] = mapped_column(JSONB)

    turns: Mapped[list[CallTurn]] = relationship(
        back_populates="call", order_by="CallTurn.turn_index"
    )

    __table_args__ = (Index("ix_calls_tenant_id", "tenant_id"),)


class CallTurn(Base, TimestampMixin, TenantScoped):
    """One turn of a call. `content` holds the (redacted/summarized, per M7)
    text of that turn — raw transcripts are DB rows behind tenant-scoped
    access, never logged (see docs/adr/0002).
    """

    __tablename__ = "call_turns"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    call_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calls.id"), nullable=False)
    turn_index: Mapped[int]
    role: Mapped[str]  # "caller" | "agent"
    content: Mapped[str]

    call: Mapped[Call] = relationship(back_populates="turns")

    __table_args__ = (
        UniqueConstraint("call_id", "turn_index", name="uq_call_turn_index"),
        Index("ix_call_turns_tenant_id", "tenant_id"),
    )


class Job(Base, TimestampMixin, TenantScoped):
    """A service job created from a call: the diagnosed issue and quote,
    before it becomes a confirmed Booking.

    `property_id` is nullable (docs/adr/0022): a physical service address
    only makes sense for a business that dispatches to one — a discovery
    call or support ticket for an IT/software client has no property at
    all.
    """

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    call_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calls.id"), nullable=False)
    property_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("properties.id"))
    diagnosis_summary: Mapped[str | None]
    quoted_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    status: Mapped[str] = mapped_column(default="draft")  # draft|quoted|booked|cancelled

    __table_args__ = (Index("ix_jobs_tenant_id", "tenant_id"),)


class Booking(Base, TimestampMixin, TenantScoped):
    """A confirmed technician dispatch for a job. `idempotency_key` is what
    makes "book this job" safe to retry: a network timeout followed by a
    client retry must create at most one Booking, never two double-dispatches.
    Enforced with a unique constraint, not just app-level checking, for the
    same reason RLS enforces tenancy at the DB layer (see docs/adr/0003).
    """

    __tablename__ = "bookings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id"), nullable=False)
    technician_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("technicians.id"), nullable=False)
    slot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("availability_slots.id"), nullable=False)
    idempotency_key: Mapped[str]
    status: Mapped[str] = mapped_column(default="confirmed")  # confirmed|cancelled

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_booking_idempotency"),
        Index("ix_bookings_tenant_id", "tenant_id"),
    )


class Approval(Base, TimestampMixin, TenantScoped):
    """A human-in-the-loop approval gate (M4): emergency dispatch, a discount,
    anything high-impact enough to need sign-off before the agent acts on it.
    """

    __tablename__ = "approvals"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id"), nullable=False)
    kind: Mapped[str]  # "emergency_dispatch" | "discount" | ...
    payload: Mapped[dict[str, object]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(default="pending")  # pending|approved|rejected
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_approvals_tenant_id", "tenant_id"),)


class Document(Base, TimestampMixin, TenantScoped):
    """A source document (equipment manual, troubleshooting guide, price
    book PDF, ...) ingested into the knowledge layer (M3). `version` and
    `effective_date` exist specifically for stale/conflicting-document
    resolution (docs/adr/0009) — when two chunks disagree, the system
    prefers the one from the document with the later effective_date.
    """

    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    title: Mapped[str]
    doc_type: Mapped[str]  # "manual" | "troubleshooting_guide" | "price_book" | ...
    equipment_type: Mapped[str | None]  # ties to Equipment.equipment_type, for filtering
    source_url: Mapped[str | None]
    version: Mapped[str]
    effective_date: Mapped[date]

    chunks: Mapped[list[Chunk]] = relationship(back_populates="document")

    __table_args__ = (Index("ix_documents_tenant_id", "tenant_id"),)


class Chunk(Base, TimestampMixin, TenantScoped):
    """One retrievable passage of a Document. `embedding` is nullable
    because a chunk exists (and is immediately full-text searchable) the
    moment it's created by the chunker, before the embedding call — a
    document with embedding failures partway through ingestion is still
    partially searchable via full-text, not entirely broken.

    `content_tsv` is a Postgres GENERATED column (computed by Postgres
    itself from `content`, not by the application) — it can never drift
    out of sync with the text it indexes.
    """

    __tablename__ = "chunks"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), nullable=False)
    chunk_index: Mapped[int]
    content: Mapped[str]
    token_count: Mapped[int]
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    content_tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', content)", persisted=True)
    )

    document: Mapped[Document] = relationship(back_populates="chunks")

    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_chunk_document_index"),
        Index("ix_chunks_tenant_id", "tenant_id"),
        # These two were created via raw DDL in the M3 migration (HNSW/GIN
        # aren't things op.create_index's simple form expresses) — declared
        # here too, matching that DDL exactly, so autogenerate recognizes
        # them as already existing instead of proposing to drop them on
        # every future migration that touches an unrelated table. Same
        # recurring false-positive already fixed for tenant_id indexes
        # across every other model; this was the one pair that slipped
        # through because it was never expressed as a SQLAlchemy Index()
        # in the first place.
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_content_tsv_gin", "content_tsv", postgresql_using="gin"),
    )
