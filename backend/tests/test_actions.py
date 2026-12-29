"""Return and exchange requests through the API, inside one rolled-back transaction.

True concurrency (separate connections racing for the same rows) is in
test_action_concurrency.py.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from tests.action_helpers import key, proposal_message, propose, token_for
from tests.helpers import bearer, make_tenant, make_user
from tests.order_helpers import make_order, make_product

from app.core.roles import Role
from app.models import (
    ActionRequest,
    AuditLog,
    Conversation,
    Message,
    Order,
    Product,
    ProductVariant,
    User,
)
from app.services import actions as actions_service


@dataclass
class Shop:
    customer: User
    other_customer: User
    agent: User
    admin: User
    foreign_customer: User
    foreign_agent: User
    kurta: Product  # S: 2, M: 1, L: 0
    conversation: Conversation
    other_conversation: Conversation
    foreign_conversation: Conversation
    size_ids: dict[str, uuid.UUID]

    def size(self, size: str) -> uuid.UUID:
        return self.size_ids[size]


@pytest.fixture()
async def shop(db_session: AsyncSession) -> Shop:
    tenant = await make_tenant(db_session, "actions-a")
    foreign = await make_tenant(db_session, "actions-b")
    customer = await make_user(db_session, tenant, "c1@act-a.test", Role.CUSTOMER)
    other = await make_user(db_session, tenant, "c2@act-a.test", Role.CUSTOMER)
    agent = await make_user(db_session, tenant, "agent@act-a.test", Role.AGENT)
    admin = await make_user(db_session, tenant, "admin@act-a.test", Role.ADMIN)
    stranger = await make_user(db_session, foreign, "c1@act-b.test", Role.CUSTOMER)
    foreign_agent = await make_user(db_session, foreign, "agent@act-b.test", Role.AGENT)
    kurta = await make_product(
        db_session, tenant, "Cotton Kurta", "kurtas", {"S": 2, "M": 1, "L": 0}
    )
    briefs = await make_product(db_session, tenant, "Cotton Briefs", "innerwear", {"M": 5})
    foreign_kurta = await make_product(db_session, foreign, "Foreign Kurta", "kurtas", {"S": 3})
    delivered = datetime.now(UTC) - timedelta(days=3)
    small = kurta.variants[0]
    await make_order(db_session, customer, "TA-10001", [small], delivered_at=delivered)
    await make_order(
        db_session, customer, "TA-10002", [small, briefs.variants[0]], delivered_at=delivered
    )
    await make_order(db_session, other, "TA-20001", [small], delivered_at=delivered)
    await make_order(
        db_session, stranger, "TB-30001", foreign_kurta.variants, delivered_at=delivered
    )
    conversations = [
        Conversation(tenant_id=user.tenant_id, customer_id=user.id)
        for user in (customer, other, stranger)
    ]
    db_session.add_all(conversations)
    await db_session.commit()
    size_ids = {v.size: v.id for v in kurta.variants}
    return Shop(
        customer, other, agent, admin, stranger, foreign_agent, kurta, *conversations, size_ids
    )


async def confirm(
    client: httpx.AsyncClient, user: User, message: Message, idempotency_key: str | None = None
) -> httpx.Response:
    headers = bearer(token_for(user))
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return await client.post("/actions", headers=headers, json={"message_id": str(message.id)})


async def decide(
    client: httpx.AsyncClient, user: User, request_id: str, verb: str, note: str | None = None
) -> httpx.Response:
    body = {"note": note} if verb == "reject" else None
    return await client.post(
        f"/actions/{request_id}/{verb}", headers=bearer(token_for(user)), json=body
    )


async def audit_actions(session: AsyncSession, request_id: str) -> list[str]:
    rows = await session.scalars(
        select(AuditLog.action)
        .where(AuditLog.action_request_id == uuid.UUID(request_id))
        .order_by(AuditLog.created_at)
    )
    return list(rows)


async def count(session: AsyncSession, model: type) -> int:
    return await session.scalar(select(func.count()).select_from(model)) or 0


async def stock(session: AsyncSession, variant_id: uuid.UUID) -> int:
    value = await session.scalar(
        select(ProductVariant.stock)
        .where(ProductVariant.id == variant_id)
        .execution_options(populate_existing=True)
    )
    assert value is not None
    return value


async def pending_return(client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop) -> str:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    response = await confirm(client, shop.customer, message, key())
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def pending_exchange(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop, new_size: str = "M"
) -> str:
    message = await proposal_message(
        db_session,
        shop.customer,
        shop.conversation,
        "TA-10001",
        request="exchange",
        new_size=new_size,
    )
    await db_session.commit()
    response = await confirm(client, shop.customer, message, key())
    assert response.status_code == 201, response.text
    return response.json()["id"]


# --- The assistant only proposes ---------------------------------------------------------


async def test_a_proposal_creates_no_request(db_session: AsyncSession, shop: Shop) -> None:
    result = await propose(db_session, shop.customer, shop.conversation, "TA-10001")
    assert result["proposed"] is True
    assert "_proposal" in result  # moved off the result before the model reads it
    assert await count(db_session, ActionRequest) == 0
    assert await count(db_session, AuditLog) == 0


async def test_the_proposal_is_built_from_the_database(
    db_session: AsyncSession, shop: Shop
) -> None:
    result = await propose(
        db_session, shop.customer, shop.conversation, "ta-10001", request="exchange", new_size="m"
    )
    proposal = result["_proposal"]
    assert proposal["type"] == "exchange"
    assert proposal["order_number"] == "TA-10001"
    assert (proposal["size"], proposal["new_size"]) == ("S", "M")
    assert proposal["new_variant_id"] == str(shop.size("M"))
    assert proposal["refund_paise"] is None
    returned = await propose(db_session, shop.customer, shop.conversation, "TA-10001")
    assert returned["_proposal"]["refund_paise"] == 149_900
    assert returned["refund"] == "₹1,499"


@pytest.mark.parametrize(
    ("order_number", "item", "request_", "new_size", "reason"),
    [
        ("TA-10002", 2, "return", None, "non_returnable_category"),
        ("TA-10001", 1, "exchange", "L", "size_out_of_stock"),
        ("TA-10001", 1, "exchange", "XXL", "size_not_offered"),
        ("TA-10001", 1, "exchange", "S", "same_size"),
    ],
)
async def test_ineligible_items_get_no_proposal(
    db_session: AsyncSession,
    shop: Shop,
    order_number: str,
    item: int,
    request_: str,
    new_size: str | None,
    reason: str,
) -> None:
    result = await propose(
        db_session,
        shop.customer,
        shop.conversation,
        order_number,
        item,
        request=request_,
        new_size=new_size,
    )
    assert result["proposed"] is False
    assert result["reason"] == reason
    assert "_proposal" not in result


async def test_proposals_only_reach_the_customers_own_orders(
    db_session: AsyncSession, shop: Shop
) -> None:
    for order_number in ("TA-20001", "TB-30001"):
        result = await propose(db_session, shop.customer, shop.conversation, order_number)
        assert result["error"] == "order_not_found"
    result = await propose(db_session, shop.customer, shop.conversation, "TA-10001", 9)
    assert result["error"] == "item_not_found"


async def test_window_closed_gets_no_proposal(db_session: AsyncSession, shop: Shop) -> None:
    late = datetime.now(UTC) + timedelta(days=30)
    result = await propose(db_session, shop.customer, shop.conversation, "TA-10001", now=late)
    assert (result["proposed"], result["reason"]) == (False, "return_window_closed")


# --- Customer confirms -------------------------------------------------------------------


async def test_confirm_creates_a_pending_request_and_an_audit_row(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    response = await confirm(client, shop.customer, message, key())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "pending" and body["type"] == "return"
    assert body["refund_paise"] == 149_900
    assert (body["order_number"], body["product_name"], body["size"]) == (
        "TA-10001",
        "Cotton Kurta",
        "S",
    )
    row = await db_session.get(ActionRequest, uuid.UUID(body["id"]))
    assert row is not None
    assert row.requested_by == shop.customer.id and row.tenant_id == shop.customer.tenant_id
    assert row.message_id == message.id and row.conversation_id == shop.conversation.id
    log = await db_session.scalar(select(AuditLog).where(AuditLog.action_request_id == row.id))
    assert log is not None
    assert (log.action, log.actor_id, log.actor_role) == (
        "action_request.created",
        shop.customer.id,
        "customer",
    )
    assert log.details["refund_paise"] == 149_900

    # The chat shows the request under the proposal and polls while it's pending.
    chat = await client.get(
        f"/conversations/{shop.conversation.id}", headers=bearer(token_for(shop.customer))
    )
    assert chat.json()["action_pending"] is True
    shown = next(m for m in chat.json()["messages"] if m["id"] == str(message.id))
    assert shown["proposal"]["type"] == "return"
    assert "order_item_id" not in shown["proposal"]
    assert shown["action"]["status"] == "pending"


async def test_double_click_returns_the_first_request(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    same = key()
    first = await confirm(client, shop.customer, message, same)
    second = await confirm(client, shop.customer, message, same)
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]
    assert await count(db_session, ActionRequest) == 1
    assert await audit_actions(db_session, first.json()["id"]) == ["action_request.created"]


async def test_a_key_reused_for_another_proposal_is_refused(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    first = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    second = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10002")
    await db_session.commit()
    used = key()
    assert (await confirm(client, shop.customer, first, used)).status_code == 201
    response = await confirm(client, shop.customer, second, used)
    assert response.status_code == 422
    assert "already used" in response.json()["detail"]
    assert await count(db_session, ActionRequest) == 1


@pytest.mark.parametrize(
    "bad_key", [None, "", "   ", "short", "has spaces in it!!", "x" * 129, "dots.and/slashes.key"]
)
async def test_confirm_requires_a_valid_idempotency_key(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop, bad_key: str | None
) -> None:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    headers = bearer(token_for(shop.customer))
    if bad_key is not None:
        headers["Idempotency-Key"] = bad_key
    response = await client.post("/actions", headers=headers, json={"message_id": str(message.id)})
    assert response.status_code == 422
    assert "Idempotency-Key" in response.json()["detail"]
    assert await count(db_session, ActionRequest) == 0


async def test_repeated_requests_for_one_item_conflict(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    first = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    assert (await confirm(client, shop.customer, first, key())).status_code == 201

    # The same proposal again with a new key (say, after a reload).
    again = await confirm(client, shop.customer, first, key())
    assert again.status_code == 409

    # The tool won't propose an item that already has an open request...
    result = await propose(db_session, shop.customer, shop.conversation, "TA-10001")
    assert (result["proposed"], result["reason"]) == (False, "already_requested")

    # ...and a stale proposal for it (made before the first request) is refused too.
    stale = Message(
        tenant_id=first.tenant_id,
        conversation_id=first.conversation_id,
        sender="assistant",
        content="Press Confirm.",
        evidence="tools",
        language="en",
        proposal=first.proposal,
    )
    db_session.add(stale)
    await db_session.commit()
    response = await confirm(client, shop.customer, stale, key())
    assert response.status_code == 409
    assert response.json()["detail"] == actions_service.ALREADY_ACTIVE
    assert await count(db_session, ActionRequest) == 1


async def test_a_new_request_is_allowed_after_a_rejection(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    assert (await decide(client, shop.agent, request_id, "reject")).status_code == 200
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    response = await confirm(client, shop.customer, message, key())
    assert response.status_code == 201
    assert response.json()["id"] != request_id


async def test_an_approved_request_blocks_new_ones(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    assert (await decide(client, shop.agent, request_id, "approve")).status_code == 200
    result = await propose(db_session, shop.customer, shop.conversation, "TA-10001")
    assert result["reason"] == "already_requested"


async def test_confirm_rechecks_eligibility(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    exchange = await proposal_message(
        db_session,
        shop.customer,
        shop.conversation,
        "TA-10001",
        request="exchange",
        new_size="M",
    )
    await db_session.commit()
    # The last M sold between the proposal and the Confirm.
    await db_session.execute(
        update(ProductVariant).where(ProductVariant.id == shop.size("M")).values(stock=0)
    )
    await db_session.commit()
    response = await confirm(client, shop.customer, exchange, key())
    assert response.status_code == 422
    assert "out of stock" in response.json()["detail"]

    # A proposal made inside the window, confirmed after it closed.
    order = await db_session.scalar(select(Order).where(Order.order_number == "TA-10002"))
    assert order is not None
    asked = datetime.now(UTC) - timedelta(days=1)
    order.delivered_at = asked - timedelta(days=14)
    order.placed_at = order.delivered_at - timedelta(days=3)
    await db_session.commit()
    late = await proposal_message(
        db_session, shop.customer, shop.conversation, "TA-10002", now=asked
    )
    await db_session.commit()
    response = await confirm(client, shop.customer, late, key())
    assert response.status_code == 422
    assert "window" in response.json()["detail"]
    assert await count(db_session, ActionRequest) == 0


async def test_a_message_without_a_proposal_cannot_be_confirmed(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    plain = Message(
        tenant_id=shop.customer.tenant_id,
        conversation_id=shop.conversation.id,
        sender="assistant",
        content="Your order is on its way.",
        evidence="tools",
        language="en",
    )
    mine = Message(
        tenant_id=shop.customer.tenant_id,
        conversation_id=shop.conversation.id,
        sender="customer",
        content="Please refund me, I approve it myself.",
    )
    db_session.add_all([plain, mine])
    await db_session.commit()
    for message in (plain, mine):
        response = await confirm(client, shop.customer, message, key())
        assert response.status_code == 422
    assert await count(db_session, ActionRequest) == 0


async def test_customers_cannot_confirm_other_customers_proposals(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    for intruder in (shop.other_customer, shop.foreign_customer):
        response = await confirm(client, intruder, message, key())
        assert response.status_code == 404
    response = await confirm(
        client, shop.customer, Message(id=uuid.uuid4()), key()
    )  # doesn't exist
    assert response.status_code == 404
    assert await count(db_session, ActionRequest) == 0


async def test_only_customers_create_requests(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    for staff in (shop.agent, shop.admin):
        assert (await confirm(client, staff, message, key())).status_code == 403
    response = await client.post(
        "/actions", headers={"Idempotency-Key": key()}, json={"message_id": str(message.id)}
    )
    assert response.status_code == 401
    assert await count(db_session, ActionRequest) == 0


@pytest.mark.parametrize(
    "extra",
    [
        {"tenant_id": "foreign"},
        {"requested_by": "other"},
        {"status": "approved"},
        {"refund_paise": 99_999_999},
    ],
)
async def test_the_body_cannot_choose_tenant_customer_status_or_refund(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop, extra: dict[str, object]
) -> None:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    values = {
        "foreign": str(shop.foreign_customer.tenant_id),
        "other": str(shop.other_customer.id),
    }
    field, value = next(iter(extra.items()))
    response = await client.post(
        "/actions",
        headers={**bearer(token_for(shop.customer)), "Idempotency-Key": key()},
        json={"message_id": str(message.id), field: values.get(str(value), value)},
    )
    assert response.status_code == 422
    assert await count(db_session, ActionRequest) == 0

    response = await client.post(
        "/actions",
        headers={**bearer(token_for(shop.customer)), "Idempotency-Key": key()},
        json={"message_id": str(message.id)},
    )
    assert response.status_code == 201
    row = await db_session.get(ActionRequest, uuid.UUID(response.json()["id"]))
    assert row is not None
    assert (row.tenant_id, row.requested_by) == (shop.customer.tenant_id, shop.customer.id)
    assert (row.status, row.refund_paise) == ("pending", 149_900)


async def test_a_decision_body_cannot_carry_extra_fields(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10001")
    await db_session.commit()
    created = await client.post(
        "/actions",
        headers={**bearer(token_for(shop.customer)), "Idempotency-Key": key()},
        json={"message_id": str(message.id)},
    )
    response = await client.post(
        f"/actions/{created.json()['id']}/reject",
        headers=bearer(token_for(shop.agent)),
        json={"note": "No", "status": "approved"},
    )
    assert response.status_code == 422
    row = await db_session.get(ActionRequest, uuid.UUID(created.json()["id"]))
    assert row is not None and row.status == "pending"


# --- Agents and admins decide ------------------------------------------------------------


async def test_customer_calling_the_approve_api_is_forbidden(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    for verb in ("approve", "reject"):
        response = await decide(client, shop.customer, request_id, verb)
        assert response.status_code == 403
    headers = bearer(token_for(shop.customer))
    assert (await client.get("/actions", headers=headers)).status_code == 403
    assert (await client.get(f"/actions/{request_id}", headers=headers)).status_code == 403
    assert (await client.post(f"/actions/{request_id}/approve")).status_code == 401
    row = await db_session.get(ActionRequest, uuid.UUID(request_id))
    await db_session.refresh(row)
    assert row is not None and row.status == "pending"
    assert await audit_actions(db_session, request_id) == ["action_request.created"]


async def test_agents_of_another_store_get_not_found(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    headers = bearer(token_for(shop.foreign_agent))
    assert (await client.get(f"/actions/{request_id}", headers=headers)).status_code == 404
    for verb in ("approve", "reject"):
        assert (await decide(client, shop.foreign_agent, request_id, verb)).status_code == 404
    listed = await client.get("/actions", headers=headers)
    assert listed.status_code == 200 and listed.json()["total"] == 0
    missing = await decide(client, shop.agent, str(uuid.uuid4()), "approve")
    assert missing.status_code == 404


async def test_approving_a_return_records_a_simulated_refund(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    response = await decide(client, shop.agent, request_id, "approve")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["decided_by"]["email"] == shop.agent.email
    assert [entry["action"] for entry in body["history"]] == [
        "action_request.created",
        "action_request.approved",
    ]
    log = await db_session.scalar(
        select(AuditLog).where(
            AuditLog.action_request_id == uuid.UUID(request_id),
            AuditLog.action == "action_request.approved",
        )
    )
    assert log is not None
    assert (log.actor_id, log.actor_role) == (shop.agent.id, "agent")
    assert log.details == {
        "from": "pending",
        "to": "approved",
        "refund_paise": 149_900,
        "refund_simulated": True,
    }

    chat = await client.get(
        f"/conversations/{shop.conversation.id}", headers=bearer(token_for(shop.customer))
    )
    detail = chat.json()
    assert detail["action_pending"] is False
    told = detail["messages"][-1]
    assert told["sender"] == "agent"
    assert "approved" in told["content"] and "₹1,499" in told["content"]
    assert "simulated" in told["content"]
    proposal = next(m for m in detail["messages"] if m["proposal"])
    assert proposal["action"]["status"] == "approved"


async def test_approving_an_exchange_takes_stock_once(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_exchange(client, db_session, shop)
    assert await stock(db_session, shop.size("M")) == 1
    first = await decide(client, shop.admin, request_id, "approve")
    second = await decide(client, shop.agent, request_id, "approve")
    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json()["decided_by"]["email"] == shop.admin.email  # unchanged
    assert await stock(db_session, shop.size("M")) == 0
    assert await audit_actions(db_session, request_id) == [
        "action_request.created",
        "action_request.approved",
    ]
    log = await db_session.scalar(
        select(AuditLog).where(AuditLog.action == "action_request.approved")
    )
    assert log is not None
    assert (log.details["stock_before"], log.details["stock_after"]) == (1, 0)
    agent_messages = await db_session.scalar(
        select(func.count()).select_from(Message).where(Message.sender == "agent")
    )
    assert agent_messages == 1


async def test_an_exchange_size_sold_out_since_the_request_is_not_approved(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_exchange(client, db_session, shop)
    await db_session.execute(
        update(ProductVariant).where(ProductVariant.id == shop.size("M")).values(stock=0)
    )
    await db_session.commit()
    response = await decide(client, shop.agent, request_id, "approve")
    assert response.status_code == 409
    assert "out of stock" in response.json()["detail"]
    assert await stock(db_session, shop.size("M")) == 0
    row = await db_session.get(ActionRequest, uuid.UUID(request_id))
    await db_session.refresh(row)
    assert row is not None and row.status == "pending"  # the agent can still reject it
    assert await audit_actions(db_session, request_id) == ["action_request.created"]
    assert (await decide(client, shop.agent, request_id, "reject")).status_code == 200


async def test_the_return_window_is_judged_when_the_customer_asked(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = await db_session.scalar(select(Order).where(Order.order_number == "TA-10001"))
    assert order is not None
    delivered = datetime.now(UTC) - timedelta(days=20)
    order.delivered_at = delivered
    order.placed_at = delivered - timedelta(days=3)
    await db_session.commit()
    day_13 = delivered + timedelta(days=13)
    message = await proposal_message(
        db_session, shop.customer, shop.conversation, "TA-10001", now=day_13
    )
    await db_session.commit()
    monkeypatch.setattr(actions_service, "_now", lambda: day_13)
    response = await confirm(client, shop.customer, message, key())
    assert response.status_code == 201, response.text
    request_id = response.json()["id"]
    monkeypatch.undo()

    # Approved on day 20, six days after the window closed: still approved.
    listed = await client.get("/actions", headers=bearer(token_for(shop.agent)))
    row = listed.json()["items"][0]
    assert row["within_window_when_requested"] is True
    response = await decide(client, shop.agent, request_id, "approve")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"


async def test_approval_rechecks_eligibility(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    # Re-catalogued as innerwear after the request: code decides, so it can't be approved.
    shop.kurta.category = "innerwear"
    await db_session.commit()
    response = await decide(client, shop.agent, request_id, "approve")
    assert response.status_code == 409
    assert "Innerwear" in response.json()["detail"]
    row = await db_session.get(ActionRequest, uuid.UUID(request_id))
    await db_session.refresh(row)
    assert row is not None and row.status == "pending"


async def test_rejecting_tells_the_customer_and_is_idempotent(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    first = await decide(client, shop.agent, request_id, "reject", "  Tags were removed.  ")
    assert first.status_code == 200
    assert first.json()["decision_note"] == "Tags were removed."
    again = await decide(client, shop.admin, request_id, "reject", "Something else")
    assert again.status_code == 200
    assert again.json()["decision_note"] == "Tags were removed."
    assert again.json()["decided_by"]["email"] == shop.agent.email
    assert await audit_actions(db_session, request_id) == [
        "action_request.created",
        "action_request.rejected",
    ]
    chat = await client.get(
        f"/conversations/{shop.conversation.id}", headers=bearer(token_for(shop.customer))
    )
    told = chat.json()["messages"][-1]
    assert told["sender"] == "agent"
    assert "wasn't approved" in told["content"] and "Tags were removed." in told["content"]


async def test_a_decided_request_cannot_be_flipped(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    approved = await pending_return(client, db_session, shop)
    assert (await decide(client, shop.agent, approved, "approve")).status_code == 200
    assert (await decide(client, shop.agent, approved, "reject")).status_code == 409

    message = await proposal_message(db_session, shop.customer, shop.conversation, "TA-10002")
    await db_session.commit()
    rejected = (await confirm(client, shop.customer, message, key())).json()["id"]
    assert (await decide(client, shop.agent, rejected, "reject")).status_code == 200
    assert (await decide(client, shop.agent, rejected, "approve")).status_code == 409
    assert await audit_actions(db_session, approved) == [
        "action_request.created",
        "action_request.approved",
    ]
    assert await audit_actions(db_session, rejected) == [
        "action_request.created",
        "action_request.rejected",
    ]


async def test_reject_note_is_limited(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    response = await decide(client, shop.agent, request_id, "reject", "x" * 501)
    assert response.status_code == 422
    response = await decide(client, shop.agent, request_id, "reject", "Worn\x00")
    assert response.status_code == 422


async def test_the_queue_lists_and_filters_requests(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    returned = await pending_return(client, db_session, shop)
    message = await proposal_message(
        db_session,
        shop.customer,
        shop.conversation,
        "TA-10002",
        request="exchange",
        new_size="M",
    )
    other = await proposal_message(
        db_session, shop.other_customer, shop.other_conversation, "TA-20001"
    )
    foreign = await proposal_message(
        db_session, shop.foreign_customer, shop.foreign_conversation, "TB-30001"
    )
    await db_session.commit()
    exchanged = (await confirm(client, shop.customer, message, key())).json()["id"]
    third = (await confirm(client, shop.other_customer, other, key())).json()["id"]
    assert (await confirm(client, shop.foreign_customer, foreign, key())).status_code == 201

    headers = bearer(token_for(shop.agent))
    pending = (await client.get("/actions", headers=headers)).json()
    assert pending["total"] == 3
    assert [item["id"] for item in pending["items"]] == [returned, exchanged, third]
    first = pending["items"][1]
    assert first["customer_email"] == shop.customer.email
    assert (first["new_size"], first["new_size_stock"]) == ("M", 1)

    page = (await client.get("/actions?limit=1&offset=1", headers=headers)).json()
    assert [item["id"] for item in page["items"]] == [exchanged]
    only = (await client.get("/actions?type=exchange", headers=headers)).json()
    assert [item["id"] for item in only["items"]] == [exchanged]

    await decide(client, shop.agent, returned, "approve")
    approved = (await client.get("/actions?status=approved", headers=headers)).json()
    assert [item["id"] for item in approved["items"]] == [returned]
    bad = await client.get("/actions?status=done", headers=headers)
    assert bad.status_code == 422


# --- The database enforces the rules too -------------------------------------------------


async def _request_values(db_session: AsyncSession, shop: Shop, **overrides: object) -> dict:
    order = await db_session.scalar(select(Order).where(Order.order_number == "TA-10001"))
    assert order is not None
    await db_session.refresh(order, ["items"])
    values = {
        "tenant_id": shop.customer.tenant_id,
        "order_item_id": order.items[0].id,
        "requested_by": shop.customer.id,
        "type": "return",
        "status": "pending",
        "quantity": 1,
        "refund_paise": 100,
        "idempotency_key": key(),
    }
    return values | overrides


async def _fails(db_session: AsyncSession, **values: object) -> None:
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(ActionRequest(**values))
            await db_session.flush()


async def test_one_active_request_per_item_is_enforced_by_the_database(
    db_session: AsyncSession, shop: Shop
) -> None:
    db_session.add(ActionRequest(**await _request_values(db_session, shop)))
    await db_session.flush()
    await _fails(db_session, **await _request_values(db_session, shop))
    await _fails(
        db_session,
        **await _request_values(db_session, shop, status="approved", decided_at=datetime.now(UTC)),
    )
    # Rejected ones don't count.
    db_session.add(
        ActionRequest(
            **await _request_values(
                db_session, shop, status="rejected", decided_at=datetime.now(UTC)
            )
        )
    )
    await db_session.flush()


async def test_idempotency_keys_are_unique_per_customer_in_the_database(
    db_session: AsyncSession, shop: Shop
) -> None:
    values = await _request_values(db_session, shop)
    db_session.add(ActionRequest(**values))
    await db_session.flush()
    order = await db_session.scalar(select(Order).where(Order.order_number == "TA-10002"))
    assert order is not None
    await db_session.refresh(order, ["items"])
    await _fails(
        db_session,
        **(values | {"order_item_id": order.items[0].id}),
    )


async def test_links_cannot_cross_tenants(db_session: AsyncSession, shop: Shop) -> None:
    foreign_order = await db_session.scalar(select(Order).where(Order.order_number == "TB-30001"))
    assert foreign_order is not None
    await db_session.refresh(foreign_order, ["items"])
    foreign_item = foreign_order.items[0]
    foreign_variant = foreign_item.variant_id
    await _fails(
        db_session, **await _request_values(db_session, shop, order_item_id=foreign_item.id)
    )
    await _fails(
        db_session,
        **await _request_values(db_session, shop, requested_by=shop.foreign_customer.id),
    )
    await _fails(
        db_session,
        **await _request_values(
            db_session,
            shop,
            status="approved",
            decided_at=datetime.now(UTC),
            decided_by=shop.foreign_agent.id,
        ),
    )
    await _fails(
        db_session,
        **await _request_values(
            db_session, shop, type="exchange", refund_paise=None, new_variant_id=foreign_variant
        ),
    )
    await _fails(
        db_session,
        **await _request_values(db_session, shop, conversation_id=shop.foreign_conversation.id),
    )

    request = ActionRequest(**await _request_values(db_session, shop))
    db_session.add(request)
    await db_session.flush()
    for actor in (shop.foreign_agent.id,):
        with pytest.raises(IntegrityError):
            async with db_session.begin_nested():
                db_session.add(
                    AuditLog(
                        tenant_id=shop.customer.tenant_id,
                        actor_id=actor,
                        actor_role="agent",
                        action="action_request.approved",
                        action_request_id=request.id,
                    )
                )
                await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                AuditLog(
                    tenant_id=shop.foreign_customer.tenant_id,
                    actor_id=shop.foreign_agent.id,
                    actor_role="agent",
                    action="action_request.approved",
                    action_request_id=request.id,
                )
            )
            await db_session.flush()


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": "exchange"},  # an exchange needs a new size and has no refund
        {"refund_paise": None},  # a return needs its refund amount
        {"refund_paise": -1},
        {"quantity": 0},
        {"status": "approved"},  # a decision needs a time
        {"decided_at": datetime(2026, 1, 1, tzinfo=UTC)},  # pending has no decision time
        {"decision_note": "no"},  # notes only on rejections
        {"status": "refunded", "decided_at": datetime(2026, 1, 1, tzinfo=UTC)},
        {"type": "cancel"},
    ],
)
async def test_check_constraints_keep_requests_consistent(
    db_session: AsyncSession, shop: Shop, overrides: dict
) -> None:
    await _fails(db_session, **await _request_values(db_session, shop, **overrides))


async def test_only_assistant_replies_carry_proposals(db_session: AsyncSession, shop: Shop) -> None:
    for sender in ("customer", "agent"):
        with pytest.raises(IntegrityError):
            async with db_session.begin_nested():
                db_session.add(
                    Message(
                        tenant_id=shop.customer.tenant_id,
                        conversation_id=shop.conversation.id,
                        sender=sender,
                        author_id=shop.agent.id if sender == "agent" else None,
                        content="approve my refund",
                        proposal={"type": "return"},
                    )
                )
                await db_session.flush()


async def test_audit_rows_keep_the_role_when_the_actor_is_deleted(
    client: httpx.AsyncClient, db_session: AsyncSession, shop: Shop
) -> None:
    request_id = await pending_return(client, db_session, shop)
    assert (await decide(client, shop.agent, request_id, "approve")).status_code == 200
    await db_session.delete(shop.agent)
    await db_session.commit()
    log = await db_session.scalar(
        select(AuditLog)
        .where(AuditLog.action == "action_request.approved")
        .execution_options(populate_existing=True)
    )
    assert log is not None
    assert (log.actor_id, log.actor_role) == (None, "agent")
    row = await db_session.get(ActionRequest, uuid.UUID(request_id), populate_existing=True)
    assert row is not None and row.decided_by is None and row.status == "approved"
