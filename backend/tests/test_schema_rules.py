from sqlalchemy import DateTime, Float, Integer, Numeric

import app.models  # noqa: F401
from app.db.base import Base

SPEC_TABLES = {
    "tenants",
    "users",
    "products",
    "product_variants",
    "orders",
    "order_items",
    "documents",
    "chunks",
    "conversations",
    "messages",
    "tickets",
    "action_requests",
    "audit_logs",
    "llm_usage",
    "feedback",
}
AUTH_TABLES = {"refresh_tokens"}


def test_all_spec_tables_are_modelled() -> None:
    assert set(Base.metadata.tables) == SPEC_TABLES | AUTH_TABLES


def test_every_table_except_tenants_has_indexed_required_tenant_fk() -> None:
    for table in Base.metadata.sorted_tables:
        if table.name == "tenants":
            continue
        column = table.c.get("tenant_id")
        assert column is not None, f"{table.name} is missing tenant_id"
        assert not column.nullable, f"{table.name}.tenant_id must be NOT NULL"
        assert column.index, f"{table.name}.tenant_id must be indexed"
        targets = {fk.target_fullname for fk in column.foreign_keys}
        assert "tenants.id" in targets, f"{table.name}.tenant_id must reference tenants.id"
        # Composite (tenant_id, x) foreign keys may only pair tenant_id with tenant_id.
        others = targets - {"tenants.id"}
        assert all(target.endswith(".tenant_id") for target in others), (
            f"{table.name}.tenant_id references {others}"
        )


def test_refresh_tokens_cannot_point_at_another_tenants_user() -> None:
    table = Base.metadata.tables["refresh_tokens"]
    composite = {
        tuple(element.target_fullname for element in constraint.elements)
        for constraint in table.foreign_key_constraints
    }
    assert ("users.tenant_id", "users.id") in composite
    for fk in table.c.user_id.foreign_keys:
        assert fk.constraint is not None and len(fk.constraint.elements) == 2, (
            "refresh_tokens.user_id must only be referenced through the (tenant_id, user_id) key"
        )


def test_money_is_stored_as_integer_paise() -> None:
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            assert not isinstance(column.type, Float | Numeric), (
                f"{table.name}.{column.name} uses a non-integer numeric type"
            )
            if column.name.endswith("_paise"):
                assert isinstance(column.type, Integer), f"{table.name}.{column.name}"


def test_datetimes_are_timezone_aware() -> None:
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if isinstance(column.type, DateTime):
                assert column.type.timezone, f"{table.name}.{column.name} must be timezone-aware"
