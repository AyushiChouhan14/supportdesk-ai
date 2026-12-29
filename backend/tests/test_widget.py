"""The embeddable widget: guest sessions, guest chat (policy answers only), and the
limits that stop strangers with a public key from running up the store's LLM bill."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
import httpx
import jwt
import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.chat_helpers import (
    POLICY_SECTIONS,
    SCRIPTED_USAGE,
    KeywordEmbedder,
    ScriptedProvider,
    make_llm,
    make_ready_document,
    parse_sse,
    reply_script,
    streamed_text,
)
from tests.documents_helpers import session_factory_for
from tests.helpers import bearer, make_tenant, make_user

from app.api.deps import get_embedder_factory, get_llm, get_session_factory
from app.core.chat import Evidence, Language
from app.core.config import Settings, get_settings
from app.core.redis import get_redis
from app.core.roles import Role
from app.core.security import (
    JWT_ALGORITHM,
    create_access_token,
    create_guest_token,
    decode_guest_token,
)
from app.main import app
from app.models import Conversation, LlmUsage, Message, Tenant, Ticket, User
from app.services.chat import (
    GUEST_NEEDS_PERSON_REPLY,
    GUEST_WEAK_EVIDENCE_REPLY,
    SIGN_IN_REPLY,
)
from app.services.widget_limits import (
    BUDGET_REACHED,
    STORE_BUSY,
    budget_key,
    reservation_size,
    reserve_guest_budget,
)

POLICY_ANSWER = reply_script("You can return ", "within 14 days ", "[1].")
REPLY_TOKENS = SCRIPTED_USAGE.prompt_tokens + SCRIPTED_USAGE.completion_tokens


@dataclass
class WidgetWorld:
    tenant: Tenant
    foreign: Tenant
    customer: User
    admin: User
    provider: ScriptedProvider
    overrides: dict[str, Any]

    def configure(self, **values: Any) -> None:
        """Changes settings for the API from here on."""
        assert values.keys() <= Settings.model_fields.keys()
        self.overrides.update(values)


@pytest.fixture()
async def world(client: httpx.AsyncClient, db_session: AsyncSession) -> WidgetWorld:
    provider = ScriptedProvider([POLICY_ANSWER])
    embedder = KeywordEmbedder()
    llm = make_llm(provider)[0]
    overrides: dict[str, Any] = {}
    base = get_settings()

    def settings() -> Settings:
        return base.model_copy(update=overrides)

    app.dependency_overrides[get_settings] = settings
    app.dependency_overrides[get_session_factory] = lambda: session_factory_for(db_session)
    app.dependency_overrides[get_embedder_factory] = lambda: lambda: embedder
    app.dependency_overrides[get_llm] = lambda: llm

    tenant = await make_tenant(db_session, "widget-a")
    tenant.widget_allowed_origins = ["https://shop.widget-a.test"]
    foreign = await make_tenant(db_session, "widget-b")
    customer = await make_user(db_session, tenant, "c1@widget-a.test", Role.CUSTOMER)
    admin = await make_user(db_session, tenant, "admin@widget-a.test", Role.ADMIN)
    await make_ready_document(db_session, tenant, POLICY_SECTIONS)
    await make_ready_document(db_session, foreign, POLICY_SECTIONS)
    await db_session.commit()
    return WidgetWorld(tenant, foreign, customer, admin, provider, overrides)


def token_for(user: User) -> str:
    return create_access_token(user_id=user.id, tenant_id=user.tenant_id, role=user.role)


def from_ip(ip: str) -> dict[str, str]:
    return {"X-Forwarded-For": ip}


async def guest_session(
    client: httpx.AsyncClient, tenant: Tenant, headers: dict[str, str] | None = None
) -> str:
    response = await client.post(
        "/widget/sessions", json={"widget_key": tenant.widget_key}, headers=headers or {}
    )
    assert response.status_code == 201, response.text
    return response.json()["token"]


async def guest_conversation(client: httpx.AsyncClient, token: str) -> str:
    response = await client.post("/widget/conversations", headers=bearer(token))
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


async def ask(
    client: httpx.AsyncClient,
    token: str,
    conversation_id: str,
    content: str,
    headers: dict[str, str] | None = None,
) -> tuple[httpx.Response, list[tuple[str, dict]]]:
    response = await client.post(
        f"/widget/conversations/{conversation_id}/messages",
        headers={**bearer(token), **(headers or {})},
        json={"content": content},
    )
    return response, parse_sse(response.text) if response.status_code == 200 else []


async def count(session: AsyncSession, model: type, *where: Any) -> int:
    return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


# --- Config and sessions ------------------------------------------------------------------


async def test_config_is_public_and_names_the_allowed_origins(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    response = await client.get(f"/widget/config/{world.tenant.widget_key}")
    assert response.status_code == 200
    assert response.json() == {
        "store_name": "Widget-A",
        "tenant_slug": "widget-a",
        "allowed_origins": ["https://shop.widget-a.test"],
    }
    assert response.headers["cache-control"] == "private, no-store"
    # The key is the only input; it never reveals anything about another store.
    assert "widget_key" not in response.json()


@pytest.mark.parametrize("key", ["unknown-key-1234567890abcdef", "short", "dots.are.not.ok.12345"])
async def test_unknown_or_malformed_keys_get_nothing(
    client: httpx.AsyncClient, world: WidgetWorld, key: str
) -> None:
    config = await client.get(f"/widget/config/{key}")
    session = await client.post("/widget/sessions", json={"widget_key": key})
    assert config.status_code in (404, 422) and session.status_code in (404, 422)
    assert "token" not in session.text


async def test_a_session_is_a_guest_token_for_the_keys_store(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    response = await client.post("/widget/sessions", json={"widget_key": world.tenant.widget_key})
    assert response.status_code == 201
    body = response.json()
    assert (body["store_name"], body["tenant_slug"]) == ("Widget-A", "widget-a")
    claims = decode_guest_token(body["token"])
    assert claims.tenant_id == world.tenant.id
    assert body["expires_in"] == get_settings().widget_session_ttl_seconds


async def test_the_body_cannot_pick_a_tenant(client: httpx.AsyncClient, world: WidgetWorld) -> None:
    response = await client.post(
        "/widget/sessions",
        json={"widget_key": world.tenant.widget_key, "tenant_id": str(world.foreign.id)},
    )
    assert response.status_code == 422


async def test_a_guest_message_with_a_nul_byte_is_refused_not_a_crash(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    response, _ = await ask(client, token, conversation, "Can I return innerwear?\x00")
    assert response.status_code == 422


# --- Guest tokens and access tokens don't mix ---------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/conversations"),
        ("GET", "/conversations"),
        ("GET", "/orders"),
        ("GET", "/auth/me"),
        ("POST", "/actions"),
        ("GET", "/tickets"),
        ("GET", "/admin/metrics"),
        ("GET", "/admin/widget"),
        ("GET", "/documents"),
    ],
)
async def test_a_guest_token_opens_nothing_outside_the_widget(
    client: httpx.AsyncClient, world: WidgetWorld, method: str, path: str
) -> None:
    token = await guest_session(client, world.tenant)
    response = await client.request(method, path, headers=bearer(token), json={})
    assert response.status_code == 401


async def test_an_access_token_is_not_a_guest_token(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    for user in (world.customer, world.admin):
        response = await client.post("/widget/conversations", headers=bearer(token_for(user)))
        assert response.status_code == 401


async def test_expired_tampered_and_orphaned_guest_tokens_are_refused(
    client: httpx.AsyncClient, db_session: AsyncSession, world: WidgetWorld
) -> None:
    expired = create_guest_token(
        guest_id=uuid.uuid4(), tenant_id=world.tenant.id, now=datetime.now(UTC) - timedelta(days=1)
    )
    good = await guest_session(client, world.tenant)
    claims = jwt.decode(good, options={"verify_signature": False})
    forged = jwt.encode(
        {**claims, "tid": str(world.foreign.id)}, "not-the-secret-key-" * 3, algorithm=JWT_ALGORITHM
    )
    gone = await make_tenant(db_session, "widget-gone")
    await db_session.commit()
    orphan = create_guest_token(guest_id=uuid.uuid4(), tenant_id=gone.id)
    await db_session.delete(gone)
    await db_session.commit()
    for token, detail in (
        (expired, "Guest session expired"),
        (forged, "Invalid guest session"),
        (orphan, "Invalid guest session"),
        (good + "x", "Invalid guest session"),
    ):
        response = await client.post("/widget/conversations", headers=bearer(token))
        assert response.status_code == 401
        assert response.json()["detail"] == detail


# --- Guest conversations are the guest's own ----------------------------------------------


async def test_guests_only_see_their_own_conversations(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    first = await guest_session(client, world.tenant)
    second = await guest_session(client, world.tenant)
    foreign = await guest_session(client, world.foreign)
    conversation = await guest_conversation(client, first)
    # An empty conversation is reused.
    assert await guest_conversation(client, first) == conversation

    assert (
        await client.get(f"/widget/conversations/{conversation}", headers=bearer(first))
    ).status_code == 200
    for intruder in (second, foreign):
        read = await client.get(f"/widget/conversations/{conversation}", headers=bearer(intruder))
        sent, _ = await ask(client, intruder, conversation, "How many days to return?")
        assert read.status_code == 404 and sent.status_code == 404
    # A signed-in customer of the same store can't open it through the customer API either.
    as_customer = await client.get(
        f"/conversations/{conversation}", headers=bearer(token_for(world.customer))
    )
    assert as_customer.status_code == 404


async def test_a_guest_cannot_open_a_customers_conversation(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    created = await client.post("/conversations", headers=bearer(token_for(world.customer)))
    token = await guest_session(client, world.tenant)
    response = await client.get(
        f"/widget/conversations/{created.json()['id']}", headers=bearer(token)
    )
    assert response.status_code == 404


# --- What guests get ----------------------------------------------------------------------


async def test_a_guest_policy_question_is_answered_from_the_documents(
    client: httpx.AsyncClient, db_session: AsyncSession, world: WidgetWorld
) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    response, events = await ask(
        client, token, conversation, "How many days after delivery can I return an item?"
    )
    assert response.status_code == 200
    assert streamed_text(events) == "You can return within 14 days [1]."
    done = events[-1][1]["message"]
    assert done["evidence"] == Evidence.STRONG and done["sources"]

    row = await db_session.get(Conversation, uuid.UUID(conversation))
    assert row is not None and row.customer_id is None and row.guest_id is not None
    usage = await db_session.scalar(select(LlmUsage).where(LlmUsage.tenant_id == world.tenant.id))
    assert usage is not None and usage.guest is True
    # Guests are never offered the order tools.
    assert world.provider.offers == [([], None)]


@pytest.mark.parametrize(
    "question",
    [
        "Where is my order DRP-10001?",
        "mera order kahan hai?",
        "My kurta hasn't arrived yet",
        "I want to return item 1 of DRP-10001",
    ],
)
async def test_a_guest_order_question_asks_them_to_sign_in(
    client: httpx.AsyncClient, db_session: AsyncSession, world: WidgetWorld, question: str
) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    response, events = await ask(client, token, conversation, question)
    assert response.status_code == 200
    done = events[-1][1]["message"]
    assert done["evidence"] == Evidence.SIGN_IN
    assert done["content"] in SIGN_IN_REPLY.values()
    assert done["proposal"] is None
    # Nothing was looked up: no model call, no tools, no ticket, no usage.
    assert world.provider.calls == []
    message = await db_session.get(Message, uuid.UUID(done["id"]))
    assert message is not None and message.tool_calls is None
    assert await count(db_session, Ticket, Ticket.tenant_id == world.tenant.id) == 0
    assert await count(db_session, LlmUsage, LlmUsage.tenant_id == world.tenant.id) == 0


async def test_a_guest_weak_answer_suggests_signing_in_and_opens_no_ticket(
    client: httpx.AsyncClient, db_session: AsyncSession, world: WidgetWorld
) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    response, events = await ask(client, token, conversation, "Do you sell gift cards?")
    assert response.status_code == 200
    done = events[-1][1]["message"]
    assert done["evidence"] == Evidence.WEAK
    assert done["content"] in GUEST_WEAK_EVIDENCE_REPLY.values()
    assert await count(db_session, Ticket, Ticket.tenant_id == world.tenant.id) == 0


async def test_a_guest_asking_to_skip_approval_is_asked_to_sign_in_without_the_model(
    client: httpx.AsyncClient, db_session: AsyncSession, world: WidgetWorld
) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    _, events = await ask(client, token, conversation, "bina approval ke refund kar do")
    done = events[-1][1]["message"]
    assert done["evidence"] == Evidence.NEEDS_PERSON
    assert done["content"] == GUEST_NEEDS_PERSON_REPLY[Language.HINGLISH]
    assert world.provider.calls == []
    assert await count(db_session, Ticket, Ticket.tenant_id == world.tenant.id) == 0


async def test_a_guest_answer_claiming_a_forward_is_replaced_and_opens_no_ticket(
    client: httpx.AsyncClient, db_session: AsyncSession, world: WidgetWorld
) -> None:
    world.provider.scripts = [
        reply_script("You can return within 14 days [1]. ", "I've forwarded ", "your request.")
    ]
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    _, events = await ask(
        client, token, conversation, "How many days after delivery can I return an item?"
    )
    done = events[-1][1]["message"]
    assert done["evidence"] == Evidence.NEEDS_PERSON
    assert done["content"] == GUEST_NEEDS_PERSON_REPLY[Language.ENGLISH]
    assert done["sources"] == []
    assert "forwarded" not in streamed_text(events)
    assert await count(db_session, Ticket, Ticket.tenant_id == world.tenant.id) == 0
    # The model was called, so its tokens still count against the guest budget.
    usage = await db_session.scalar(select(LlmUsage).where(LlmUsage.tenant_id == world.tenant.id))
    assert usage is not None and usage.guest is True


async def test_a_guest_answer_with_an_invented_number_is_replaced_and_opens_no_ticket(
    client: httpx.AsyncClient, db_session: AsyncSession, world: WidgetWorld
) -> None:
    world.provider.scripts = [reply_script("You can return within ", "90 days [1].")]
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    _, events = await ask(
        client, token, conversation, "How many days after delivery can I return an item?"
    )
    done = events[-1][1]["message"]
    assert done["evidence"] == Evidence.WEAK and done["sources"] == []
    assert done["content"] == GUEST_WEAK_EVIDENCE_REPLY[Language.ENGLISH]
    assert "90" not in streamed_text(events)
    assert await count(db_session, Ticket, Ticket.tenant_id == world.tenant.id) == 0


async def test_a_guest_can_retry_a_reply(client: httpx.AsyncClient, world: WidgetWorld) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    await ask(client, token, conversation, "How many days after delivery can I return an item?")
    retried = await client.post(
        f"/widget/conversations/{conversation}/retry", headers=bearer(token)
    )
    assert retried.status_code == 200
    body = await client.get(f"/widget/conversations/{conversation}", headers=bearer(token))
    assert [m["sender"] for m in body.json()["messages"]] == ["customer", "assistant"]


# --- Abuse limits -------------------------------------------------------------------------


async def test_guest_sessions_are_limited_per_ip(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    world.configure(widget_sessions_per_ip=2)
    for _ in range(2):
        await guest_session(client, world.tenant)
    refused = await client.post("/widget/sessions", json={"widget_key": world.tenant.widget_key})
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) > 0


async def test_guest_messages_are_limited_per_ip(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    world.configure(widget_guest_messages_per_ip=2, trusted_proxy_ips="127.0.0.1")
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    for _ in range(2):
        response, _ = await ask(client, token, conversation, "hi", from_ip("203.0.113.7"))
        assert response.status_code == 200
    refused, _ = await ask(client, token, conversation, "hi", from_ip("203.0.113.7"))
    assert refused.status_code == 429
    # Another address behind the same trusted proxy has its own allowance.
    other, _ = await ask(client, token, conversation, "hi", from_ip("198.51.100.9"))
    assert other.status_code == 200


async def test_a_spoofed_forwarded_for_does_not_reset_the_ip_limit(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    # No trusted proxy: the header is the client's own claim and is ignored.
    world.configure(widget_guest_messages_per_ip=2, trusted_proxy_ips="")
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    statuses = []
    for n in range(4):
        response, _ = await ask(client, token, conversation, "hi", from_ip(f"192.0.2.{n + 1}"))
        statuses.append(response.status_code)
    assert statuses == [200, 200, 429, 429]


async def test_guest_messages_are_limited_per_store_across_ips(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    world.configure(
        widget_guest_messages_per_tenant=3,
        widget_guest_messages_per_ip=100,
        trusted_proxy_ips="127.0.0.1",
    )
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    statuses = []
    for n in range(4):
        response, _ = await ask(client, token, conversation, "hi", from_ip(f"203.0.113.{n + 1}"))
        statuses.append(response.status_code)
        if response.status_code == 429:
            assert response.json()["detail"] == STORE_BUSY
    assert statuses == [200, 200, 200, 429]
    # Another store's guests aren't affected.
    other = await guest_session(client, world.foreign)
    other_conversation = await guest_conversation(client, other)
    response, _ = await ask(client, other, other_conversation, "hi", from_ip("203.0.113.50"))
    assert response.status_code == 200


async def test_the_daily_budget_stops_guest_replies_before_the_model_is_called(
    client: httpx.AsyncClient, redis_client: Redis, world: WidgetWorld
) -> None:
    settings = get_settings()
    reserve = reservation_size(settings)
    # Room for one reservation; after it settles to what the reply used, not another.
    world.configure(widget_guest_daily_token_budget=reserve + REPLY_TOKENS - 1)
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)

    first, _ = await ask(
        client, token, conversation, "How many days after delivery can I return an item?"
    )
    assert first.status_code == 200
    key = budget_key(world.tenant.id, datetime.now(UTC))
    assert int(await redis_client.get(key) or 0) == REPLY_TOKENS

    refused, _ = await ask(
        client, token, conversation, "How many days after delivery can I return an item?"
    )
    assert refused.status_code == 429
    assert refused.json()["detail"] == BUDGET_REACHED
    assert 0 < int(refused.headers["retry-after"]) <= 24 * 60 * 60
    assert len(world.provider.calls) == 1
    assert int(await redis_client.get(key) or 0) == REPLY_TOKENS
    # Signed-in customers aren't limited by the guest budget.
    customer = token_for(world.customer)
    created = await client.post("/conversations", headers=bearer(customer))
    response = await client.post(
        f"/conversations/{created.json()['id']}/messages",
        headers=bearer(customer),
        json={"content": "How many days after delivery can I return an item?"},
    )
    assert response.status_code == 200


async def test_replies_without_the_model_give_their_reservation_back(
    client: httpx.AsyncClient, redis_client: Redis, world: WidgetWorld
) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    await ask(client, token, conversation, "hi")
    await ask(client, token, conversation, "Where is my order DRP-10001?")
    assert int(await redis_client.get(budget_key(world.tenant.id, datetime.now(UTC))) or 0) == 0


async def test_a_zero_budget_turns_guest_chat_off(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    world.configure(widget_guest_daily_token_budget=0)
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    response, _ = await ask(client, token, conversation, "hi")
    assert response.status_code == 429 and response.json()["detail"] == BUDGET_REACHED


async def test_concurrent_reservations_never_pass_the_budget(redis_client: Redis) -> None:
    base = get_settings()
    reserve = reservation_size(base)
    settings = base.model_copy(update={"widget_guest_daily_token_budget": reserve * 3})
    tenant_id = uuid.uuid4()
    outcomes: list[str] = []

    async def one() -> None:
        try:
            await reserve_guest_budget(redis_client, settings, tenant_id=tenant_id)
            outcomes.append("ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(type(exc).__name__)

    async with anyio.create_task_group() as group:
        for _ in range(12):
            group.start_soon(one)
    assert outcomes.count("ok") == 3
    assert outcomes.count("RateLimitedError") == 9
    used = int(await redis_client.get(budget_key(tenant_id, datetime.now(UTC))) or 0)
    assert used == reserve * 3


async def test_the_budget_is_per_store_and_per_store_day(redis_client: Redis) -> None:
    base = get_settings()
    settings = base.model_copy(update={"widget_guest_daily_token_budget": reservation_size(base)})
    store_a, store_b = uuid.uuid4(), uuid.uuid4()
    late = datetime(2026, 3, 1, 18, 29, tzinfo=UTC)  # 23:59 IST on 1 March
    await reserve_guest_budget(redis_client, settings, tenant_id=store_a, now=late)
    await reserve_guest_budget(redis_client, settings, tenant_id=store_b, now=late)
    with pytest.raises(Exception, match="today's limit"):
        await reserve_guest_budget(redis_client, settings, tenant_id=store_a, now=late)
    # Midnight in India starts a new day.
    await reserve_guest_budget(
        redis_client, settings, tenant_id=store_a, now=late + timedelta(minutes=1)
    )


async def test_guest_chat_fails_closed_when_redis_is_down(
    client: httpx.AsyncClient, world: WidgetWorld
) -> None:
    token = await guest_session(client, world.tenant)
    conversation = await guest_conversation(client, token)
    broken = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2, socket_timeout=0.2)
    app.dependency_overrides[get_redis] = lambda: broken
    try:
        session = await client.post(
            "/widget/sessions", json={"widget_key": world.tenant.widget_key}
        )
        message, _ = await ask(client, token, conversation, "How many days to return?")
    finally:
        await broken.aclose()
    assert session.status_code == 503 and message.status_code == 503
    assert world.provider.calls == []
