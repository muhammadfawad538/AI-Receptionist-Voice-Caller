"""Schema-shape tests: enforce the tenant_id convention itself, in code —
so a future model that forgets `tenant_id` (or wrongly adds it to shared
reference data) fails CI immediately, not in a later RLS-related incident.
"""

from __future__ import annotations

from dispatch.db.models import Base, TenantScoped

# Tables that intentionally have no single tenant owner. Today this is only
# `tenants` itself (it IS the tenant, not owned by one). Add a table here
# only with a one-line reason — this list is a deliberate exception list,
# not a place to dump "forgot to scope it" bugs.
_INTENTIONALLY_UNSCOPED_TABLES = {"tenants"}


def test_every_tenant_owned_table_has_tenant_id_column() -> None:
    for mapper in Base.registry.mappers:
        model = mapper.class_
        table_name = mapper.local_table.name
        is_tenant_scoped = issubclass(model, TenantScoped)

        if table_name in _INTENTIONALLY_UNSCOPED_TABLES:
            assert not is_tenant_scoped, (
                f"{table_name} is in the unscoped exception list but inherits "
                f"TenantScoped — remove it from one or the other."
            )
            continue

        assert is_tenant_scoped, (
            f"{table_name} has no tenant owner declared. Either inherit "
            f"TenantScoped, or add it to _INTENTIONALLY_UNSCOPED_TABLES with "
            f"a reason if it's genuinely shared reference data."
        )
        assert "tenant_id" in mapper.columns, (
            f"{table_name} is TenantScoped but has no tenant_id column"
        )


def test_every_table_has_timestamps() -> None:
    for mapper in Base.registry.mappers:
        columns = mapper.columns
        table_name = mapper.local_table.name
        assert "created_at" in columns, f"{table_name} is missing created_at"
        assert "updated_at" in columns, f"{table_name} is missing updated_at"


def test_booking_idempotency_key_is_unique_per_tenant() -> None:
    """A retried booking request (same idempotency_key) must be rejected by
    the schema itself, not rely on application code remembering to check.
    """
    bookings_table = Base.metadata.tables["bookings"]
    unique_constraints = {
        tuple(sorted(col.name for col in constraint.columns))
        for constraint in bookings_table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("idempotency_key", "tenant_id") in unique_constraints
