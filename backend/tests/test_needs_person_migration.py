"""The needs_person migration round-trips, and its downgrade refuses to drop those replies."""

import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from tests.test_action_migration import _config, _make_tenant

BEFORE_NEEDS_PERSON = "b5e8d2f1c047"


def _insert_reply(connection, tenant: uuid.UUID, conversation: uuid.UUID) -> None:  # type: ignore[no-untyped-def]
    connection.execute(
        text(
            "INSERT INTO messages (id, tenant_id, conversation_id, sender, content, evidence) "
            "VALUES (:id, :tenant, :conversation, 'assistant', 'x', 'needs_person')"
        ),
        {"id": uuid.uuid4(), "tenant": tenant, "conversation": conversation},
    )


def test_downgrade_refuses_needs_person_replies_and_round_trips(migrated_database: str) -> None:
    config = _config(migrated_database)
    engine = create_engine(migrated_database)
    tenant = None
    try:
        with engine.begin() as connection:
            tenant = _make_tenant(connection)
            conversation = uuid.uuid4()
            connection.execute(
                text(
                    "INSERT INTO conversations (id, tenant_id, guest_id) "
                    "VALUES (:id, :tenant, :guest)"
                ),
                {"id": conversation, "tenant": tenant, "guest": uuid.uuid4()},
            )
            _insert_reply(connection, tenant, conversation)

        with pytest.raises(Exception, match="needs_person replies"):
            command.downgrade(config, BEFORE_NEEDS_PERSON)

        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM messages WHERE conversation_id = :id"), {"id": conversation}
            )
        command.downgrade(config, BEFORE_NEEDS_PERSON)
        with pytest.raises(Exception, match="ck_messages_evidence"):
            with engine.begin() as connection:
                _insert_reply(connection, tenant, conversation)

        command.upgrade(config, "head")
        with engine.begin() as connection:
            _insert_reply(connection, tenant, conversation)
    finally:
        command.upgrade(config, "head")
        if tenant is not None:
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant})
        engine.dispose()
