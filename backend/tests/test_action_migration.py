"""The Phase 7 migration rebuilds action_requests and audit_logs, refusing to drop rows."""

import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

BACKEND_DIR = Path(__file__).resolve().parents[1]
BEFORE_ACTIONS = "f3a8c1d2e905"


def _config(url: str) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.attributes["database_url"] = url
    return config


def _make_tenant(connection) -> uuid.UUID:  # type: ignore[no-untyped-def]
    tenant = uuid.uuid4()
    connection.execute(
        text("INSERT INTO tenants (id, name, slug, widget_key) VALUES (:id, 'M', :slug, :key)"),
        {"id": tenant, "slug": f"mig7-{tenant.hex[:8]}", "key": tenant.hex},
    )
    return tenant


def test_upgrade_refuses_to_drop_old_rows_and_round_trips(migrated_database: str) -> None:
    config = _config(migrated_database)
    engine = create_engine(migrated_database)
    command.downgrade(config, BEFORE_ACTIONS)
    tenant = None
    try:
        columns = {c["name"] for c in inspect(engine).get_columns("action_requests")}
        assert "approved_by" in columns and "requested_by" not in columns
        with engine.begin() as connection:
            tenant = _make_tenant(connection)
            connection.execute(
                text(
                    "INSERT INTO audit_logs (id, tenant_id, action) VALUES (:id, :tenant, 'legacy')"
                ),
                {"id": uuid.uuid4(), "tenant": tenant},
            )
        with pytest.raises(Exception, match="audit_logs has rows"):
            command.upgrade(config, "head")
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM audit_logs WHERE tenant_id = :t"), {"t": tenant})
        command.upgrade(config, "head")

        inspector = inspect(engine)
        columns = {c["name"] for c in inspector.get_columns("action_requests")}
        assert {"requested_by", "requested_at", "new_variant_id", "refund_paise"} <= columns
        indexes = {i["name"] for i in inspector.get_indexes("action_requests")}
        assert "uq_action_requests_one_active_per_item" in indexes
        assert "proposal" in {c["name"] for c in inspector.get_columns("messages")}
    finally:
        command.upgrade(config, "head")
        if tenant is not None:
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant})
        engine.dispose()


def test_downgrade_refuses_to_drop_requests(migrated_database: str) -> None:
    config = _config(migrated_database)
    engine = create_engine(migrated_database)
    tenant = None
    try:
        with engine.begin() as connection:
            tenant = _make_tenant(connection)
            connection.execute(
                text(
                    "INSERT INTO audit_logs (id, tenant_id, actor_role, action) "
                    "VALUES (:id, :tenant, 'admin', 'action_request.created')"
                ),
                {"id": uuid.uuid4(), "tenant": tenant},
            )
        with pytest.raises(Exception, match="audit_logs has rows"):
            command.downgrade(config, BEFORE_ACTIONS)
        assert "requested_by" in {c["name"] for c in inspect(engine).get_columns("action_requests")}
    finally:
        command.upgrade(config, "head")
        if tenant is not None:
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant})
        engine.dispose()
