"""The Phase 8 migration round-trips, and its downgrade refuses to drop guest data."""

import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from tests.test_action_migration import _config, _make_tenant

BEFORE_WIDGET = "a1c7e4b9d206"


def _columns(engine, table: str) -> set[str]:  # type: ignore[no-untyped-def]
    return {c["name"] for c in inspect(engine).get_columns(table)}


def test_downgrade_refuses_guest_data_and_round_trips(migrated_database: str) -> None:
    config = _config(migrated_database)
    engine = create_engine(migrated_database)
    tenant = None
    try:
        with engine.begin() as connection:
            tenant = _make_tenant(connection)
            user = uuid.uuid4()
            connection.execute(
                text(
                    "INSERT INTO users (id, tenant_id, email, password_hash, role) "
                    "VALUES (:id, :tenant, 'c@mig8.test', 'x', 'customer')"
                ),
                {"id": user, "tenant": tenant},
            )
            guest_conversation = uuid.uuid4()
            connection.execute(
                text(
                    "INSERT INTO conversations (id, tenant_id, guest_id) "
                    "VALUES (:id, :tenant, :guest)"
                ),
                {"id": guest_conversation, "tenant": tenant, "guest": uuid.uuid4()},
            )
            customer_conversation = uuid.uuid4()
            connection.execute(
                text(
                    "INSERT INTO conversations (id, tenant_id, customer_id) "
                    "VALUES (:id, :tenant, :user)"
                ),
                {"id": customer_conversation, "tenant": tenant, "user": user},
            )
            connection.execute(
                text(
                    "INSERT INTO messages (id, tenant_id, conversation_id, sender, content, "
                    "evidence) VALUES (:id, :tenant, :conversation, 'assistant', 'x', 'sign_in')"
                ),
                {"id": uuid.uuid4(), "tenant": tenant, "conversation": customer_conversation},
            )

        with pytest.raises(Exception, match="guest conversations"):
            command.downgrade(config, BEFORE_WIDGET)
        assert "guest_id" in _columns(engine, "conversations")

        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM conversations WHERE id = :id"), {"id": guest_conversation}
            )
        with pytest.raises(Exception, match="sign_in replies"):
            command.downgrade(config, BEFORE_WIDGET)

        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM messages WHERE conversation_id = :id"),
                {"id": customer_conversation},
            )
        command.downgrade(config, BEFORE_WIDGET)
        assert "guest_id" not in _columns(engine, "conversations")
        assert "guest" not in _columns(engine, "llm_usage")
        assert "widget_allowed_origins" not in _columns(engine, "tenants")

        command.upgrade(config, "head")
        assert "guest_id" in _columns(engine, "conversations")
        assert "widget_allowed_origins" in _columns(engine, "tenants")
        indexes = {i["name"] for i in inspect(engine).get_indexes("messages")}
        assert "ix_messages_tenant_questions_created" in indexes
    finally:
        command.upgrade(config, "head")
        if tenant is not None:
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant})
        engine.dispose()


def test_a_conversation_has_exactly_one_owner(migrated_database: str) -> None:
    engine = create_engine(migrated_database)
    tenant = None
    try:
        with engine.begin() as connection:
            tenant = _make_tenant(connection)
        for columns, values in (
            ("(id, tenant_id)", "(:id, :tenant)"),
            (
                "(id, tenant_id, guest_id, status, handoff_requested_at)",
                "(:id, :tenant, :id, 'handoff_requested', now())",
            ),
        ):
            with pytest.raises(Exception, match="ck_conversations"):
                with engine.begin() as connection:
                    connection.execute(
                        text(f"INSERT INTO conversations {columns} VALUES {values}"),
                        {"id": uuid.uuid4(), "tenant": tenant},
                    )
        with pytest.raises(Exception, match="ck_llm_usage_guest_chat_reply"):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO llm_usage (id, tenant_id, kind, provider, model, status, "
                        "prompt_tokens, completion_tokens, tokens, usage_reported, latency_ms, "
                        "attempts, used_fallback, guest) VALUES (:id, :tenant, "
                        "'ticket_suggestion', 'm', 'm', 'ok', 0, 0, 0, true, 0, 1, false, true)"
                    ),
                    {"id": uuid.uuid4(), "tenant": tenant},
                )
        with pytest.raises(Exception, match="ck_tenants_widget_allowed_origins"):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE tenants SET widget_allowed_origins = "
                        "array_fill('https://a.example'::text, ARRAY[21]) WHERE id = :id"
                    ),
                    {"id": tenant},
                )
    finally:
        if tenant is not None:
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant})
        engine.dispose()
