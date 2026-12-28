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


# Single-column links between tenant-owned tables that belong to later phases. Each phase
# converts its own tables to composite (tenant_id, x_id) keys and removes them from this set.
PENDING_SINGLE_COLUMN_LINKS: set[tuple[str, str]] = set()
STORE_TABLES = {"products", "product_variants", "orders", "order_items"}
KNOWLEDGE_TABLES = {"documents", "chunks"}
CHAT_TABLES = {"conversations", "messages", "feedback", "llm_usage", "tickets"}
ACTION_TABLES = {"action_requests", "audit_logs"}


def _links_between_tenant_tables():
    for table in Base.metadata.sorted_tables:
        for constraint in table.foreign_key_constraints:
            if constraint.referred_table.name == "tenants":
                continue
            yield table.name, constraint


def test_links_between_tenant_owned_tables_use_composite_tenant_keys() -> None:
    single_column = set()
    for table_name, constraint in _links_between_tenant_tables():
        if table_name == constraint.referred_table.name:
            continue  # self-references such as refresh_tokens.replaced_by_id
        pairs = {(element.parent.name, element.column.name) for element in constraint.elements}
        if ("tenant_id", "tenant_id") in pairs:
            assert len(pairs) == 2, f"{table_name}: {pairs}"
            continue
        assert len(pairs) == 1
        single_column.add((table_name, next(iter(pairs))[0]))
    assert single_column == PENDING_SINGLE_COLUMN_LINKS


def test_store_knowledge_chat_and_action_tables_only_link_through_composite_tenant_keys() -> None:
    for table_name, constraint in _links_between_tenant_tables():
        if table_name in STORE_TABLES | KNOWLEDGE_TABLES | CHAT_TABLES | ACTION_TABLES:
            referred = constraint.referred_table.name
            columns = [element.parent.name for element in constraint.elements]
            assert columns[0] == "tenant_id" and len(columns) == 2, (
                f"{table_name} -> {referred} must use a (tenant_id, x_id) key"
            )
            # No second, single-column FK on the same column that could bypass the tenant.
            for fk in Base.metadata.tables[table_name].c[columns[1]].foreign_keys:
                assert len(fk.constraint.elements) == 2, f"{table_name}.{columns[1]}"


def test_usage_links_clear_only_their_own_column() -> None:
    # A plain SET NULL on a composite key would also null tenant_id and fail.
    table = Base.metadata.tables["llm_usage"]
    actions = {constraint.name: constraint.ondelete for constraint in table.foreign_key_constraints}
    assert actions["fk_llm_usage_tenant_conversation"] == "SET NULL (conversation_id)"
    assert actions["fk_llm_usage_tenant_message"] == "SET NULL (message_id)"


def test_ticket_and_author_links_clear_only_their_own_column() -> None:
    tickets = Base.metadata.tables["tickets"]
    actions = {c.name: c.ondelete for c in tickets.foreign_key_constraints}
    assert actions["fk_tickets_tenant_conversation"] == "CASCADE"
    assert actions["fk_tickets_tenant_assignee"] == "SET NULL (assigned_to)"
    assert actions["fk_tickets_tenant_resolver"] == "SET NULL (resolved_by)"
    messages = Base.metadata.tables["messages"]
    actions = {c.name: c.ondelete for c in messages.foreign_key_constraints}
    assert actions["fk_messages_tenant_author"] == "SET NULL (author_id)"


def test_one_open_ticket_per_conversation_is_a_partial_unique_index() -> None:
    index = next(
        i
        for i in Base.metadata.tables["tickets"].indexes
        if i.name == "uq_tickets_one_open_per_conversation"
    )
    assert index.unique
    assert [c.name for c in index.columns] == ["tenant_id", "conversation_id"]
    assert str(index.dialect_options["postgresql"]["where"]) == "status = 'open'"


def test_action_request_links_clear_only_their_own_column() -> None:
    requests = Base.metadata.tables["action_requests"]
    actions = {c.name: c.ondelete for c in requests.foreign_key_constraints}
    assert actions == {
        None: "CASCADE",  # tenant_id -> tenants.id
        "fk_action_requests_tenant_order_item": "CASCADE",
        "fk_action_requests_tenant_requester": "CASCADE",
        "fk_action_requests_tenant_decider": "SET NULL (decided_by)",
        "fk_action_requests_tenant_new_variant": "RESTRICT",
        "fk_action_requests_tenant_conversation": "SET NULL (conversation_id)",
        "fk_action_requests_tenant_message": "SET NULL (message_id)",
    }
    audit = Base.metadata.tables["audit_logs"]
    actions = {c.name: c.ondelete for c in audit.foreign_key_constraints}
    assert actions == {
        None: "CASCADE",  # tenant_id -> tenants.id
        "fk_audit_logs_tenant_actor": "SET NULL (actor_id)",
        "fk_audit_logs_tenant_action_request": "SET NULL (action_request_id)",
    }


def test_one_active_request_per_order_item_is_a_partial_unique_index() -> None:
    index = next(
        i
        for i in Base.metadata.tables["action_requests"].indexes
        if i.name == "uq_action_requests_one_active_per_item"
    )
    assert index.unique
    assert [c.name for c in index.columns] == ["tenant_id", "order_item_id"]
    assert str(index.dialect_options["postgresql"]["where"]) == (
        "status IN ('pending', 'approved')"
    )


def test_idempotency_keys_are_unique_per_customer() -> None:
    constraint = next(
        c
        for c in Base.metadata.tables["action_requests"].constraints
        if c.name == "uq_action_requests_idempotency"
    )
    assert [c.name for c in constraint.columns] == ["tenant_id", "requested_by", "idempotency_key"]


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
