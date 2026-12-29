"""Daily LLM token budgets for the whole service and for each store, on top of the
widget's guest budget (tests/test_widget.py)."""

import uuid
from datetime import UTC, datetime

import anyio
import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from tests.chat_helpers import ScriptedProvider, make_llm, reply_script
from tests.documents_helpers import session_factory_for
from tests.helpers import bearer, make_user
from tests.test_ticket_triage import pending_ticket
from tests.test_widget import (  # noqa: F401
    REPLY_TOKENS,
    WidgetWorld,
    ask,
    guest_conversation,
    guest_session,
    token_for,
    world,
)

from app.core.config import get_settings
from app.core.errors import RateLimitedError, ServiceUnavailableError
from app.core.roles import Role
from app.core.tickets import SuggestionStatus
from app.services import llm_budget, ticket_intake
from app.services.llm_budget import (
    DAILY_LIMIT_REACHED,
    global_key,
    guest_key,
    reservation_size,
    store_key,
)

QUESTION = "How many days after delivery can I return an item?"


def budgets(**values: int | None):
    return get_settings().model_copy(update=values)


async def counter(redis: Redis, key: str) -> int:
    return int(await redis.get(key) or 0)


async def customer_asks(client: httpx.AsyncClient, token: str) -> httpx.Response:
    created = await client.post("/conversations", headers=bearer(token))
    assert created.status_code == 201, created.text
    return await client.post(
        f"/conversations/{created.json()['id']}/messages",
        headers=bearer(token),
        json={"content": QUESTION},
    )


# --- Reservations ------------------------------------------------------------------------


async def test_without_budgets_no_counter_is_kept(redis_client: Redis) -> None:
    settings = budgets(llm_daily_token_budget=None, llm_daily_token_budget_per_store=None)
    reservation = await llm_budget.reserve(redis_client, settings, tenant_id=uuid.uuid4())
    await reservation.settle(123)
    assert reservation.keys == ()
    assert [key async for key in redis_client.scan_iter("llm:tokens:*")] == []


async def test_concurrent_calls_from_many_stores_never_pass_the_service_budget(
    redis_client: Redis,
) -> None:
    reserve = reservation_size(get_settings())
    settings = budgets(llm_daily_token_budget=reserve * 3)
    stores = [uuid.uuid4() for _ in range(4)]
    outcomes: list[str] = []

    async def one(tenant_id: uuid.UUID) -> None:
        try:
            await llm_budget.reserve(redis_client, settings, tenant_id=tenant_id)
            outcomes.append("ok")
        except RateLimitedError:
            outcomes.append("refused")

    async with anyio.create_task_group() as group:
        for i in range(12):
            group.start_soon(one, stores[i % 4])
    assert outcomes.count("ok") == 3 and outcomes.count("refused") == 9
    assert await counter(redis_client, global_key(datetime.now(UTC))) == reserve * 3


async def test_a_refused_call_charges_none_of_its_counters(redis_client: Redis) -> None:
    reserve = reservation_size(get_settings())
    settings = budgets(
        llm_daily_token_budget=reserve * 10,
        llm_daily_token_budget_per_store=reserve,
        widget_guest_daily_token_budget=reserve * 10,
    )
    store = uuid.uuid4()
    now = datetime.now(UTC)
    await llm_budget.reserve(redis_client, settings, tenant_id=store)
    with pytest.raises(RateLimitedError) as refused:
        await llm_budget.reserve(redis_client, settings, tenant_id=store, guest=True)
    assert refused.value.detail == DAILY_LIMIT_REACHED
    assert 0 < int(refused.value.headers["Retry-After"]) <= 24 * 60 * 60
    # Only the first call is counted: the guest counter and the service counter weren't
    # touched by the refused one.
    assert await counter(redis_client, global_key(now)) == reserve
    assert await counter(redis_client, store_key(store, now)) == reserve
    assert await counter(redis_client, guest_key(store, now)) == 0


async def test_settling_records_what_was_used_on_every_counter_once(
    redis_client: Redis,
) -> None:
    reserve = reservation_size(get_settings())
    settings = budgets(
        llm_daily_token_budget=reserve * 5,
        llm_daily_token_budget_per_store=reserve * 5,
        widget_guest_daily_token_budget=reserve * 5,
    )
    store = uuid.uuid4()
    now = datetime.now(UTC)
    reservation = await llm_budget.reserve(redis_client, settings, tenant_id=store, guest=True)
    await reservation.settle(150)
    await reservation.settle(0)
    for key in (global_key(now), store_key(store, now), guest_key(store, now)):
        assert await counter(redis_client, key) == 150


async def test_budgets_fail_closed_when_redis_is_down() -> None:
    broken = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    try:
        with pytest.raises(ServiceUnavailableError):
            await llm_budget.reserve(
                broken, budgets(llm_daily_token_budget=10**6), tenant_id=uuid.uuid4()
            )
    finally:
        await broken.aclose()


# --- Chat --------------------------------------------------------------------------------


async def test_a_store_budget_stops_customer_replies_before_the_model_is_called(
    client: httpx.AsyncClient,
    redis_client: Redis,
    world: WidgetWorld,  # noqa: F811
    db_session: AsyncSession,
) -> None:
    reserve = reservation_size(get_settings())
    world.configure(llm_daily_token_budget_per_store=reserve + REPLY_TOKENS - 1)
    customer = token_for(world.customer)

    assert (await customer_asks(client, customer)).status_code == 200
    assert await counter(redis_client, store_key(world.tenant.id, datetime.now(UTC))) == (
        REPLY_TOKENS
    )
    refused = await customer_asks(client, customer)
    assert refused.status_code == 429
    assert refused.json()["detail"] == DAILY_LIMIT_REACHED
    assert 0 < int(refused.headers["retry-after"]) <= 24 * 60 * 60
    assert len(world.provider.calls) == 1

    # Another store has its own budget.
    other = await make_user(db_session, world.foreign, "c@widget-b.test", Role.CUSTOMER)
    await db_session.commit()
    assert (await customer_asks(client, token_for(other))).status_code == 200


async def test_guest_replies_count_against_the_store_budget(
    client: httpx.AsyncClient,
    world: WidgetWorld,  # noqa: F811
) -> None:
    reserve = reservation_size(get_settings())
    world.configure(llm_daily_token_budget_per_store=reserve + REPLY_TOKENS - 1)
    guest = await guest_session(client, world.tenant)
    response, _ = await ask(client, guest, await guest_conversation(client, guest), QUESTION)
    assert response.status_code == 200

    refused = await customer_asks(client, token_for(world.customer))
    assert refused.status_code == 429 and refused.json()["detail"] == DAILY_LIMIT_REACHED


async def test_the_service_budget_is_shared_by_every_store(
    client: httpx.AsyncClient,
    world: WidgetWorld,  # noqa: F811
    db_session: AsyncSession,
) -> None:
    reserve = reservation_size(get_settings())
    world.configure(llm_daily_token_budget=reserve + REPLY_TOKENS - 1)
    assert (await customer_asks(client, token_for(world.customer))).status_code == 200

    other = await make_user(db_session, world.foreign, "c@widget-b.test", Role.CUSTOMER)
    await db_session.commit()
    refused = await customer_asks(client, token_for(other))
    assert refused.status_code == 429 and refused.json()["detail"] == DAILY_LIMIT_REACHED
    assert len(world.provider.calls) == 1


# --- Ticket suggestions -------------------------------------------------------------------


async def test_a_spent_budget_skips_the_ticket_draft_without_calling_the_model(
    db_session: AsyncSession,
) -> None:
    ticket = await pending_ticket(db_session)
    provider = ScriptedProvider([reply_script("Hi, thanks for waiting.")])

    async def spent(_tenant_id: uuid.UUID):
        raise RateLimitedError(60, DAILY_LIMIT_REACHED)

    status = await ticket_intake.draft_suggestion(
        session_factory_for(db_session), make_llm(provider)[0], ticket.tenant_id, ticket.id, spent
    )
    assert status is SuggestionStatus.FAILED
    assert provider.calls == []
    await db_session.refresh(ticket)
    assert (ticket.status, ticket.suggestion_status) == ("open", "failed")


async def test_a_ticket_draft_settles_what_it_used(
    db_session: AsyncSession, redis_client: Redis
) -> None:
    ticket = await pending_ticket(db_session)
    provider = ScriptedProvider([reply_script("Hi, thanks for waiting.")])
    settings = budgets(llm_daily_token_budget_per_store=10**6)

    async def reserve(tenant_id: uuid.UUID):
        return await llm_budget.reserve(redis_client, settings, tenant_id=tenant_id)

    status = await ticket_intake.draft_suggestion(
        session_factory_for(db_session), make_llm(provider)[0], ticket.tenant_id, ticket.id, reserve
    )
    assert status is SuggestionStatus.READY
    assert await counter(redis_client, store_key(ticket.tenant_id, datetime.now(UTC))) == (
        REPLY_TOKENS
    )
