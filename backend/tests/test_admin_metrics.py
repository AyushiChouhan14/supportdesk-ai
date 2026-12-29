"""The admin dashboard counts stored rows for the admin's own store, in store days (IST)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.helpers import bearer, make_tenant, make_user
from tests.order_helpers import make_order, make_product

from app.core.actions import ActionStatus, ActionType
from app.core.chat import Evidence, MessageStatus, Sender
from app.core.config import get_settings
from app.core.returns import store_date
from app.core.roles import Role
from app.core.security import create_access_token, create_guest_token
from app.core.tickets import TicketReason
from app.main import app
from app.models import (
    ActionRequest,
    Conversation,
    Feedback,
    LlmUsage,
    Message,
    Tenant,
    Ticket,
    User,
)
from app.services.metrics import RANGE_TOO_LONG, START_AFTER_END

RANGE = {"start": "2026-03-01", "end": "2026-03-02"}


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


# 1 March in IST runs from 28 Feb 18:30 UTC to 1 March 18:30 UTC.
BEFORE_RANGE = utc("2026-02-28 18:29:59")
MARCH_1_FIRST = utc("2026-02-28 18:30:00")
MARCH_1 = utc("2026-03-01 05:00:00")
MARCH_1_LAST = utc("2026-03-01 18:29:59")
MARCH_2_FIRST = utc("2026-03-01 18:30:00")
MARCH_2 = utc("2026-03-02 06:00:00")
AFTER_RANGE = utc("2026-03-02 18:30:00")


def token_for(user: User) -> str:
    return create_access_token(user_id=user.id, tenant_id=user.tenant_id, role=user.role)


class Store:
    """Writes rows for one tenant with explicit timestamps."""

    def __init__(self, session: AsyncSession, tenant: Tenant, customer: User) -> None:
        self.session = session
        self.tenant = tenant
        self.customer = customer

    async def conversation(self, *, guest: bool = False) -> Conversation:
        row = Conversation(
            tenant_id=self.tenant.id,
            customer_id=None if guest else self.customer.id,
            guest_id=uuid.uuid4() if guest else None,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def question(self, conversation: Conversation, at: datetime) -> Message:
        return await self._message(conversation, at, sender=Sender.CUSTOMER.value)

    async def reply(
        self,
        conversation: Conversation,
        at: datetime,
        evidence: Evidence | None = Evidence.STRONG,
        status: MessageStatus = MessageStatus.COMPLETE,
    ) -> Message:
        return await self._message(
            conversation,
            at,
            sender=Sender.ASSISTANT.value,
            evidence=evidence and evidence.value,
            status=status.value,
        )

    async def _message(self, conversation: Conversation, at: datetime, **values: Any) -> Message:
        row = Message(
            tenant_id=self.tenant.id,
            conversation_id=conversation.id,
            content="text",
            created_at=at,
            **values,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def ticket(self, conversation: Conversation, at: datetime) -> None:
        self.session.add(
            Ticket(
                tenant_id=self.tenant.id,
                conversation_id=conversation.id,
                reason=TicketReason.WEAK_EVIDENCE.value,
                created_at=at,
                updated_at=at,
            )
        )
        await self.session.flush()

    async def usage(self, at: datetime, **values: Any) -> None:
        defaults: dict[str, Any] = {
            "kind": "chat_reply",
            "provider": "mock",
            "model": "mock-1",
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "tokens": 110,
            "usage_reported": True,
            "latency_ms": 500,
            "status": "ok",
        }
        self.session.add(LlmUsage(tenant_id=self.tenant.id, created_at=at, **defaults | values))
        await self.session.flush()

    async def feedback(self, message: Message, rating: int, at: datetime) -> None:
        self.session.add(
            Feedback(
                tenant_id=self.tenant.id,
                message_id=message.id,
                rating=rating,
                created_at=at,
                updated_at=at,
            )
        )
        await self.session.flush()

    async def requests(self, specs: list[tuple[ActionType, ActionStatus, datetime]]) -> None:
        product = await make_product(
            self.session, self.tenant, "Kurta", "kurtas", {"M": 50, "L": 50}
        )
        medium, large = product.variants
        order = await make_order(
            self.session,
            self.customer,
            f"DRP-{uuid.uuid4().hex[:6]}",
            [medium] * len(specs),
            delivered_at=MARCH_1 - timedelta(days=2),
        )
        for item, (kind, status, at) in zip(order.items, specs, strict=True):
            self.session.add(
                ActionRequest(
                    tenant_id=self.tenant.id,
                    order_item_id=item.id,
                    requested_by=self.customer.id,
                    type=kind.value,
                    status=status.value,
                    quantity=1,
                    refund_paise=item.price_paise if kind is ActionType.RETURN else None,
                    new_variant_id=large.id if kind is ActionType.EXCHANGE else None,
                    idempotency_key=uuid.uuid4().hex,
                    requested_at=at,
                    decided_at=None if status is ActionStatus.PENDING else at,
                )
            )
        await self.session.flush()


async def fill(store: Store) -> None:
    """The data every assertion below is worked out from."""
    first = await store.conversation()
    second = await store.conversation()
    guest = await store.conversation(guest=True)
    old = await store.conversation()

    # Questions: two on 1 March, two on 2 March (one from a guest), two just outside.
    await store.question(first, MARCH_1_FIRST)
    await store.question(first, MARCH_1_LAST)
    await store.question(second, MARCH_2_FIRST)
    await store.question(guest, MARCH_2)
    await store.question(old, BEFORE_RANGE)
    await store.question(old, AFTER_RANGE)

    # Replies, one of each kind.
    strong = await store.reply(first, MARCH_1)
    tools = await store.reply(first, MARCH_1, Evidence.TOOLS)
    weak = await store.reply(second, MARCH_2, Evidence.WEAK)
    await store.reply(guest, MARCH_2, Evidence.SIGN_IN)
    await store.reply(guest, MARCH_2, Evidence.NONE)
    await store.reply(second, MARCH_2, Evidence.NEEDS_PERSON)
    await store.reply(second, MARCH_2, None, MessageStatus.FAILED)
    await store.reply(second, MARCH_2, Evidence.STRONG, MessageStatus.STOPPED)
    outside = await store.reply(old, AFTER_RANGE)

    # Tickets: one for an active conversation, one for a conversation with no question in
    # range (not counted in the rate), and one after the range.
    await store.ticket(first, MARCH_1)
    await store.ticket(old, MARCH_2)
    await store.ticket(second, AFTER_RANGE)

    # Finished chat replies: latencies 100..1000 ms on 1 March, one of them a guest's.
    for n in range(1, 11):
        await store.usage(MARCH_1, latency_ms=n * 100, first_token_ms=n * 20, guest=(n == 1))
    # Not finished replies: counted in tokens, not in latency.
    await store.usage(
        MARCH_2,
        status="failed",
        latency_ms=99_999,
        prompt_tokens=50,
        completion_tokens=0,
        tokens=50,
        usage_reported=False,
    )
    await store.usage(
        MARCH_2,
        kind="ticket_suggestion",
        latency_ms=50_000,
        prompt_tokens=200,
        completion_tokens=20,
        tokens=220,
    )
    await store.usage(AFTER_RANGE, prompt_tokens=10_000, tokens=10_010)

    await store.feedback(strong, 1, MARCH_1)
    await store.feedback(tools, 1, MARCH_2)
    await store.feedback(weak, -1, MARCH_2)
    await store.feedback(outside, -1, AFTER_RANGE)

    await store.requests(
        [
            (ActionType.RETURN, ActionStatus.PENDING, MARCH_1),
            (ActionType.RETURN, ActionStatus.APPROVED, MARCH_1),
            (ActionType.RETURN, ActionStatus.APPROVED, MARCH_2),
            (ActionType.RETURN, ActionStatus.REJECTED, MARCH_2),
            (ActionType.EXCHANGE, ActionStatus.APPROVED, MARCH_2),
            (ActionType.RETURN, ActionStatus.APPROVED, AFTER_RANGE),
        ]
    )


@pytest.fixture()
async def stores(db_session: AsyncSession) -> dict[str, Any]:
    mine = await make_tenant(db_session, "metrics-a")
    theirs = await make_tenant(db_session, "metrics-b")
    people = {
        "tenant": mine,
        "admin": await make_user(db_session, mine, "admin@metrics-a.test", Role.ADMIN),
        "agent": await make_user(db_session, mine, "agent@metrics-a.test", Role.AGENT),
        "customer": await make_user(db_session, mine, "c@metrics-a.test", Role.CUSTOMER),
        "other_admin": await make_user(db_session, theirs, "admin@metrics-b.test", Role.ADMIN),
        "other_customer": await make_user(db_session, theirs, "c@metrics-b.test", Role.CUSTOMER),
    }
    await fill(Store(db_session, mine, people["customer"]))
    # The other store has the same data twice over, so any leak changes every number.
    other = Store(db_session, theirs, people["other_customer"])
    await fill(other)
    await fill(other)
    await db_session.commit()
    return people


async def metrics(
    client: httpx.AsyncClient, user: User, params: dict[str, str] | None = None
) -> httpx.Response:
    return await client.get(
        "/admin/metrics",
        params=RANGE if params is None else params,
        headers=bearer(token_for(user)),
    )


async def test_metrics_count_only_this_stores_rows_in_the_range(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    response = await metrics(client, stores["admin"])
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert (body["start"], body["end"]) == ("2026-03-01", "2026-03-02")
    assert body["questions"] == {"total": 4, "signed_in": 3, "guest": 1}
    assert body["replies"] == {
        "documents": 1,
        "order_tools": 1,
        "not_found": 1,
        "sign_in": 1,
        "needs_person": 1,
        "small_talk": 1,
        "failed": 1,
        "stopped": 1,
    }
    assert body["escalation"] == {"conversations": 3, "escalated": 1, "rate": 0.3333}
    assert body["latency"] == {
        "replies": 10,
        "p50_ms": 550,
        "p95_ms": 955,
        "first_token_p50_ms": 110,
        "first_token_p95_ms": 191,
    }
    assert body["tokens"] == {
        "prompt": 1250,
        "completion": 120,
        "total": 1370,
        "chat_replies": 1150,
        "ticket_suggestions": 220,
        "guest": 110,
        "estimated_rows": 1,
    }
    assert body["feedback"] == {"up": 2, "down": 1, "satisfaction": 0.6667}
    assert body["requests"] == {
        "returns": {"pending": 1, "approved": 2, "rejected": 1},
        "exchanges": {"pending": 0, "approved": 1, "rejected": 0},
        "refunds_paise": 2 * 149_900,
    }


async def test_days_are_store_days(client: httpx.AsyncClient, stores: dict[str, Any]) -> None:
    daily = (await metrics(client, stores["admin"])).json()["daily"]
    assert daily == [
        {
            "date": "2026-03-01",
            "questions": 2,
            "guest_questions": 0,
            "escalations": 1,
            "tokens": 1100,
            "p50_ms": 550,
            "p95_ms": 955,
        },
        {
            "date": "2026-03-02",
            "questions": 2,
            "guest_questions": 1,
            "escalations": 1,
            "tokens": 270,
            "p50_ms": None,
            "p95_ms": None,
        },
    ]


async def test_each_admin_sees_only_their_own_store(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    body = (
        await metrics(
            client,
            stores["other_admin"],
            {**RANGE, "tenant_id": str(stores["tenant"].id)},
        )
    ).json()
    assert body["questions"]["total"] == 8
    assert body["tokens"]["total"] == 2 * 1370
    assert body["requests"]["refunds_paise"] == 4 * 149_900


async def test_cost_is_estimated_only_when_prices_are_set(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={
            "llm_input_price_paise_per_million": None,
            "llm_output_price_paise_per_million": None,
        }
    )
    unpriced = (await metrics(client, stores["admin"])).json()["cost"]
    assert unpriced == {
        "estimated_paise": None,
        "input_price_paise_per_million": None,
        "output_price_paise_per_million": None,
    }
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={
            "llm_input_price_paise_per_million": 15_000,
            "llm_output_price_paise_per_million": 60_000,
        }
    )
    priced = (await metrics(client, stores["admin"])).json()["cost"]
    # 1250 prompt tokens at ₹150/M plus 120 completion tokens at ₹600/M = 25.95 paise.
    assert priced["estimated_paise"] == 26


async def test_a_range_with_no_activity_is_all_zeros(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    body = (
        await metrics(client, stores["admin"], {"start": "2025-01-01", "end": "2025-01-03"})
    ).json()
    assert body["questions"] == {"total": 0, "signed_in": 0, "guest": 0}
    assert body["escalation"]["rate"] is None
    assert body["latency"]["p50_ms"] is None and body["latency"]["replies"] == 0
    assert body["feedback"]["satisfaction"] is None
    assert body["tokens"]["total"] == 0
    assert [day["date"] for day in body["daily"]] == ["2025-01-01", "2025-01-02", "2025-01-03"]
    assert all(day["questions"] == 0 and day["p50_ms"] is None for day in body["daily"])


async def test_the_default_range_is_the_last_30_store_days(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    body = (await metrics(client, stores["admin"], {})).json()
    today = store_date(datetime.now(UTC))
    assert body["end"] == today.isoformat()
    assert body["start"] == (today - timedelta(days=29)).isoformat()
    assert len(body["daily"]) == 30


@pytest.mark.parametrize(
    ("params", "detail"),
    [
        ({"start": "2026-03-02", "end": "2026-03-01"}, START_AFTER_END),
        ({"start": "2026-01-01", "end": "2026-04-03"}, RANGE_TOO_LONG),
    ],
)
async def test_bad_ranges_are_refused(
    client: httpx.AsyncClient, stores: dict[str, Any], params: dict[str, str], detail: str
) -> None:
    response = await metrics(client, stores["admin"], params)
    assert response.status_code == 422
    assert response.json()["detail"] == detail


async def test_the_longest_range_is_allowed(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    response = await metrics(client, stores["admin"], {"start": "2026-01-01", "end": "2026-04-02"})
    assert response.status_code == 200
    assert len(response.json()["daily"]) == 92
    garbage = await metrics(client, stores["admin"], {"start": "yesterday"})
    assert garbage.status_code == 422


async def test_guest_budget_use_today_comes_from_stored_guest_replies(
    client: httpx.AsyncClient, db_session: AsyncSession, stores: dict[str, Any]
) -> None:
    store = Store(db_session, stores["tenant"], stores["customer"])
    await store.usage(datetime.now(UTC), guest=True, tokens=321)
    await store.usage(datetime.now(UTC), guest=False, tokens=999)
    await db_session.commit()
    body = (await metrics(client, stores["admin"], {})).json()
    assert body["guest_budget"] == {
        "daily_tokens": get_settings().widget_guest_daily_token_budget,
        "used_today": 321,
    }


async def test_store_budget_use_today_counts_every_call_of_this_store_only(
    client: httpx.AsyncClient, db_session: AsyncSession, stores: dict[str, Any]
) -> None:
    now = datetime.now(UTC)
    mine = Store(db_session, stores["tenant"], stores["customer"])
    other_tenant = await db_session.get(Tenant, stores["other_customer"].tenant_id)
    theirs = Store(db_session, other_tenant, stores["other_customer"])
    await mine.usage(now, guest=True, tokens=321)
    await mine.usage(now, kind="ticket_suggestion", tokens=1000)
    await mine.usage(now - timedelta(days=2), tokens=5000)
    await theirs.usage(now, tokens=7777)
    await db_session.commit()
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"llm_daily_token_budget_per_store": 50_000}
    )
    body = (await metrics(client, stores["admin"], {})).json()
    # The fixture's own rows are all in RANGE, well before today.
    assert body["llm_budget"] == {"daily_tokens": 50_000, "used_today": 1321}


async def test_no_store_budget_is_reported_as_none(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    body = (await metrics(client, stores["admin"], {})).json()
    assert body["llm_budget"]["daily_tokens"] is None


@pytest.mark.parametrize("role", ["agent", "customer"])
async def test_only_admins_see_metrics(
    client: httpx.AsyncClient, stores: dict[str, Any], role: str
) -> None:
    assert (await metrics(client, stores[role])).status_code == 403


async def test_guests_and_strangers_see_no_metrics(
    client: httpx.AsyncClient, stores: dict[str, Any]
) -> None:
    guest = create_guest_token(guest_id=uuid.uuid4(), tenant_id=stores["tenant"].id)
    as_guest = await client.get("/admin/metrics", params=RANGE, headers=bearer(guest))
    anonymous = await client.get("/admin/metrics", params=RANGE)
    assert as_guest.status_code == 401 and anonymous.status_code == 401
