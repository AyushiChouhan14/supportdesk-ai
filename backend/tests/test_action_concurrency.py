"""Races on real, separate database connections with committed data.

The other API tests share one connection and one transaction, so they can't show what
happens when two requests really overlap. Here every request gets its own session from
the app's pool. Where the overlap matters, a separate connection holds a row lock while
the requests start, and the test waits until Postgres reports them all blocked on it, so
they are guaranteed to contend for the row once it's released.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import delete, func, select, text
from tests.action_helpers import key, proposal_message, token_for
from tests.helpers import bearer, make_tenant, make_user
from tests.order_helpers import make_order, make_product

from app.core.roles import Role
from app.db.session import SessionLocal, engine
from app.main import app
from app.models import ActionRequest, AuditLog, Conversation, Message, Order, ProductVariant, Tenant
from app.models import User as UserModel

LAST_SIZE_STOCK = 1


@dataclass
class Race:
    tenant_id: uuid.UUID
    customers: list[UserModel]
    agent: UserModel
    admin: UserModel
    # One proposal per customer: return of order item 1 / exchange of it to size M.
    returns: list[Message]
    exchanges: list[Message]
    last_size_id: uuid.UUID


@pytest.fixture()
async def race() -> AsyncIterator[Race]:
    """Five customers who each bought the same kurta in S. Size M has one left."""
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as session:
        tenant = await make_tenant(session, f"race-{tag}")
        agent = await make_user(session, tenant, f"agent@{tag}.test", Role.AGENT)
        admin = await make_user(session, tenant, f"admin@{tag}.test", Role.ADMIN)
        kurta = await make_product(
            session, tenant, "Race Kurta", "kurtas", {"S": 5, "M": LAST_SIZE_STOCK}
        )
        small, medium = kurta.variants
        delivered = datetime.now(UTC) - timedelta(days=2)
        customers, returns, exchanges = [], [], []
        for n in range(5):
            customer = await make_user(session, tenant, f"c{n}@{tag}.test", Role.CUSTOMER)
            await make_order(session, customer, f"RC-{n + 1:05d}", [small], delivered_at=delivered)
            conversation = Conversation(tenant_id=tenant.id, customer_id=customer.id)
            session.add(conversation)
            await session.flush()
            number = f"RC-{n + 1:05d}"
            returns.append(await proposal_message(session, customer, conversation, number))
            exchanges.append(
                await proposal_message(
                    session, customer, conversation, number, request="exchange", new_size="M"
                )
            )
            customers.append(customer)
        await session.commit()
        world = Race(tenant.id, customers, agent, admin, returns, exchanges, medium.id)
    app.dependency_overrides.clear()  # the real get_db: one pooled session per request
    try:
        yield world
    finally:
        async with SessionLocal() as session:
            # Orders first: their lines cascade to the requests, which hold RESTRICT links.
            await session.execute(delete(Order).where(Order.tenant_id == world.tenant_id))
            await session.execute(delete(Tenant).where(Tenant.id == world.tenant_id))
            await session.commit()


@pytest.fixture()
async def api() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@asynccontextmanager
async def holding_lock(sql: str, **params: object) -> AsyncIterator[None]:
    """Holds row locks from another connection until the block ends."""
    async with engine.connect() as connection:
        transaction = await connection.begin()
        await connection.execute(text(sql), params)
        try:
            yield
        finally:
            await transaction.rollback()


async def wait_until_blocked(count: int) -> None:
    for _ in range(500):
        # A new transaction each time: pg_stat_activity is a snapshot per transaction.
        async with engine.connect() as connection:
            blocked = await connection.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
        if blocked >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"expected {count} requests waiting on the lock, saw {blocked}")


async def confirm(
    api: httpx.AsyncClient, customer: UserModel, message: Message, idempotency_key: str
) -> httpx.Response:
    return await api.post(
        "/actions",
        headers={**bearer(token_for(customer)), "Idempotency-Key": idempotency_key},
        json={"message_id": str(message.id)},
    )


async def decide(api: httpx.AsyncClient, user: UserModel, request_id: str, verb: str):
    body = {} if verb == "reject" else None
    return await api.post(
        f"/actions/{request_id}/{verb}", headers=bearer(token_for(user)), json=body
    )


async def confirmed(api: httpx.AsyncClient, race: Race, messages: Sequence[Message]) -> list[str]:
    ids = []
    for customer, message in zip(race.customers, messages, strict=False):
        response = await confirm(api, customer, message, key())
        assert response.status_code == 201, response.text
        ids.append(response.json()["id"])
    return ids


async def db_value(statement):  # type: ignore[no-untyped-def]
    async with SessionLocal() as session:
        return await session.scalar(statement)


async def audit_count(tenant_id: uuid.UUID, action: str) -> int:
    return await db_value(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.tenant_id == tenant_id, AuditLog.action == action)
    )


async def test_double_clicks_create_one_request(api: httpx.AsyncClient, race: Race) -> None:
    customer, message, same = race.customers[0], race.returns[0], key()
    responses = await asyncio.gather(*[confirm(api, customer, message, same) for _ in range(6)])
    codes = sorted(r.status_code for r in responses)
    assert codes == [200] * 5 + [201], [r.text for r in responses]
    assert len({r.json()["id"] for r in responses}) == 1
    rows = await db_value(
        select(func.count())
        .select_from(ActionRequest)
        .where(ActionRequest.tenant_id == race.tenant_id)
    )
    assert rows == 1
    assert await audit_count(race.tenant_id, "action_request.created") == 1


async def test_two_requests_for_one_item_at_once_make_one(
    api: httpx.AsyncClient, race: Race
) -> None:
    customer = race.customers[0]
    responses = await asyncio.gather(
        confirm(api, customer, race.returns[0], key()),
        confirm(api, customer, race.exchanges[0], key()),
    )
    assert sorted(r.status_code for r in responses) == [201, 409], [r.text for r in responses]
    rows = await db_value(
        select(func.count())
        .select_from(ActionRequest)
        .where(ActionRequest.tenant_id == race.tenant_id, ActionRequest.status == "pending")
    )
    assert rows == 1


async def test_concurrent_approvals_approve_once(api: httpx.AsyncClient, race: Race) -> None:
    [request_id] = await confirmed(api, race, race.exchanges[:1])
    async with holding_lock(
        "SELECT 1 FROM action_requests WHERE id = :id FOR UPDATE", id=uuid.UUID(request_id)
    ):
        tasks = [
            asyncio.create_task(decide(api, user, request_id, "approve"))
            for user in (race.agent, race.admin, race.agent, race.admin)
        ]
        await wait_until_blocked(4)
    responses = await asyncio.gather(*tasks)
    assert [r.status_code for r in responses] == [200] * 4, [r.text for r in responses]
    assert {r.json()["status"] for r in responses} == {"approved"}
    assert len({r.json()["decided_by"]["id"] for r in responses}) == 1
    stock = await db_value(
        select(ProductVariant.stock).where(ProductVariant.id == race.last_size_id)
    )
    assert stock == LAST_SIZE_STOCK - 1  # taken once
    assert await audit_count(race.tenant_id, "action_request.approved") == 1
    told = await db_value(
        select(func.count())
        .select_from(Message)
        .where(Message.tenant_id == race.tenant_id, Message.sender == "agent")
    )
    assert told == 1


async def test_two_requests_for_the_last_item_in_stock(api: httpx.AsyncClient, race: Race) -> None:
    first, second = await confirmed(api, race, race.exchanges[:2])
    async with holding_lock(
        "SELECT 1 FROM product_variants WHERE id = :id FOR UPDATE", id=race.last_size_id
    ):
        tasks = [
            asyncio.create_task(decide(api, race.agent, first, "approve")),
            asyncio.create_task(decide(api, race.admin, second, "approve")),
        ]
        await wait_until_blocked(2)
    responses = await asyncio.gather(*tasks)
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    loser = next(r for r in responses if r.status_code == 409)
    assert "out of stock" in loser.json()["detail"]
    stock = await db_value(
        select(ProductVariant.stock).where(ProductVariant.id == race.last_size_id)
    )
    assert stock == 0
    statuses = await db_value(
        select(func.array_agg(ActionRequest.status)).where(
            ActionRequest.tenant_id == race.tenant_id
        )
    )
    assert sorted(statuses) == ["approved", "pending"]  # the other can still be rejected
    assert await audit_count(race.tenant_id, "action_request.approved") == 1


async def test_a_stampede_never_oversells(api: httpx.AsyncClient, race: Race) -> None:
    """Five exchanges for one unit, approved all at once without any staging."""
    ids = await confirmed(api, race, race.exchanges)
    responses = await asyncio.gather(*[decide(api, race.agent, i, "approve") for i in ids])
    assert sorted(r.status_code for r in responses) == [200] + [409] * 4
    stock = await db_value(
        select(ProductVariant.stock).where(ProductVariant.id == race.last_size_id)
    )
    assert stock == 0
    assert await audit_count(race.tenant_id, "action_request.approved") == 1


async def test_approve_and_reject_at_once_decide_once(api: httpx.AsyncClient, race: Race) -> None:
    [request_id] = await confirmed(api, race, race.returns[:1])
    async with holding_lock(
        "SELECT 1 FROM action_requests WHERE id = :id FOR UPDATE", id=uuid.UUID(request_id)
    ):
        tasks = [
            asyncio.create_task(decide(api, race.agent, request_id, "approve")),
            asyncio.create_task(decide(api, race.admin, request_id, "reject")),
        ]
        await wait_until_blocked(2)
    responses = await asyncio.gather(*tasks)
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    decided = await audit_count(race.tenant_id, "action_request.approved") + await audit_count(
        race.tenant_id, "action_request.rejected"
    )
    assert decided == 1


async def test_a_customer_racing_the_approve_api_changes_nothing(
    api: httpx.AsyncClient, race: Race
) -> None:
    [request_id] = await confirmed(api, race, race.returns[:1])
    customer = race.customers[0]
    responses = await asyncio.gather(
        *[decide(api, customer, request_id, "approve") for _ in range(3)]
    )
    assert [r.status_code for r in responses] == [403] * 3
    status = await db_value(
        select(ActionRequest.status).where(ActionRequest.id == uuid.UUID(request_id))
    )
    assert status == "pending"
    assert await audit_count(race.tenant_id, "action_request.approved") == 0
