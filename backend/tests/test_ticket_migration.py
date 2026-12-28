"""Upgrading from Phase 5 turns existing handoff requests into tickets."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

BACKEND_DIR = Path(__file__).resolve().parents[1]
BEFORE_TICKETS = "e5c2a9d4b710"


def _config(url: str) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.attributes["database_url"] = url
    return config


def test_upgrade_opens_tickets_for_existing_handoff_requests(migrated_database: str) -> None:
    config = _config(migrated_database)
    engine = create_engine(migrated_database)
    tenant, customer = uuid.uuid4(), uuid.uuid4()
    waiting, chatting, legacy = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    legacy_ticket = uuid.uuid4()
    command.downgrade(config, BEFORE_TICKETS)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, widget_key) "
                    "VALUES (:id, 'Migrate', :slug, :key)"
                ),
                {"id": tenant, "slug": f"mig-{tenant.hex[:8]}", "key": tenant.hex},
            )
            connection.execute(
                text(
                    "INSERT INTO users (id, tenant_id, email, password_hash, role) "
                    "VALUES (:id, :tenant, 'c@mig.test', 'x', 'customer')"
                ),
                {"id": customer, "tenant": tenant},
            )
            asked_at = datetime.now(UTC) - timedelta(hours=1)
            for conversation, status, handoff in [
                (waiting, "handoff_requested", asked_at),
                (chatting, "open", None),
                (legacy, "handoff_requested", asked_at),
            ]:
                connection.execute(
                    text(
                        "INSERT INTO conversations (id, tenant_id, customer_id, status, "
                        "handoff_requested_at) VALUES (:id, :tenant, :customer, :status, :handoff)"
                    ),
                    {
                        "id": conversation,
                        "tenant": tenant,
                        "customer": customer,
                        "status": status,
                        "handoff": handoff,
                    },
                )
            # A ticket in the old shape, with a category the new schema doesn't have.
            connection.execute(
                text(
                    "INSERT INTO tickets (id, tenant_id, conversation_id, status, priority, "
                    "category, version) VALUES (:id, :tenant, :conversation, 'open', 'normal', "
                    "'general', 1)"
                ),
                {"id": legacy_ticket, "tenant": tenant, "conversation": legacy},
            )

        command.upgrade(config, "head")

        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT t.id, t.conversation_id, t.status, t.reason, t.category, t.priority, "
                    "t.suggestion_status, t.version, t.created_at = c.handoff_requested_at "
                    "FROM tickets t JOIN conversations c ON c.id = t.conversation_id "
                    "WHERE t.tenant_id = :tenant"
                ),
                {"tenant": tenant},
            ).all()
        by_conversation = {row.conversation_id: row for row in rows}
        assert set(by_conversation) == {waiting, legacy}  # no ticket for a plain chat
        backfilled = by_conversation[waiting]
        assert (backfilled.status, backfilled.reason, backfilled.category) == (
            "open",
            "customer_request",
            "other",
        )
        assert (backfilled.priority, backfilled.suggestion_status, backfilled.version) == (
            "normal",
            "none",
            1,
        )
        assert backfilled[-1] is True  # waiting since the customer asked
        kept = by_conversation[legacy]
        assert kept.id == legacy_ticket and kept.category == "other"
    finally:
        command.upgrade(config, "head")
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant})
        engine.dispose()
