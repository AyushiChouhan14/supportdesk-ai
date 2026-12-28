import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from tests.chat_helpers import (
    POLICY_SECTIONS,
    KeywordEmbedder,
    ScriptedProvider,
    make_llm,
    make_ready_document,
    parse_sse,
    reply_script,
    streamed_text,
    tool_step,
)
from tests.documents_helpers import session_factory_for
from tests.helpers import bearer, make_tenant, make_user
from tests.order_helpers import make_order, make_product, make_return_request

from app.api.deps import get_embedder_factory, get_llm, get_session_factory
from app.core.actions import ActionStatus
from app.core.chat import Language
from app.core.config import get_settings
from app.core.order_status import OrderStatus
from app.core.roles import Role
from app.core.security import create_access_token
from app.llm.client import LlmClient
from app.llm.providers import LlmRequestError, MockProvider, Usage
from app.main import app
from app.models import ActionRequest, AuditLog, LlmUsage, Message, Order, Ticket, User
from app.services import chat
from app.services.chat import NEEDS_PERSON_REPLY, PROPOSAL_REPLY, WEAK_EVIDENCE_REPLY
from app.services.conversations import start_conversation

TOOL_NAMES = [
    "list_my_orders",
    "get_order_status",
    "check_return_eligibility",
    "propose_return_or_exchange",
]


@dataclass
class World:
    customer: User
    customer_token: str
    other_token: str
    foreign_token: str
    llm: dict


@pytest.fixture()
def provider() -> ScriptedProvider:
    return ScriptedProvider([reply_script("unused")])


@pytest.fixture()
def embedder() -> KeywordEmbedder:
    return KeywordEmbedder()


def token_for(user: User) -> str:
    return create_access_token(user_id=user.id, tenant_id=user.tenant_id, role=user.role)


@pytest.fixture()
async def world(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    provider: ScriptedProvider,
    embedder: KeywordEmbedder,
) -> World:
    holder = {"llm": make_llm(provider)[0]}
    app.dependency_overrides[get_session_factory] = lambda: session_factory_for(db_session)
    app.dependency_overrides[get_embedder_factory] = lambda: lambda: embedder
    app.dependency_overrides[get_llm] = lambda: holder["llm"]

    tenant = await make_tenant(db_session, "chat-tools-a")
    foreign = await make_tenant(db_session, "chat-tools-b")
    customer = await make_user(db_session, tenant, "c1@ct-a.test", Role.CUSTOMER)
    other = await make_user(db_session, tenant, "c2@ct-a.test", Role.CUSTOMER)
    stranger = await make_user(db_session, foreign, "c1@ct-b.test", Role.CUSTOMER)
    kurta = await make_product(db_session, tenant, "Cotton Kurta", "kurtas", {"S": 2, "M": 0})
    foreign_kurta = await make_product(db_session, foreign, "Foreign Kurta", "kurtas", {"S": 1})
    now = datetime.now(UTC)
    await make_order(
        db_session, customer, "TA-10001", kurta.variants[:1], delivered_at=now - timedelta(days=3)
    )
    await make_order(
        db_session,
        customer,
        "TA-10002",
        kurta.variants[:1],
        status=OrderStatus.SHIPPED,
        placed_at=now - timedelta(days=1),
    )
    await make_order(
        db_session, other, "TA-20001", kurta.variants[:1], delivered_at=now - timedelta(days=1)
    )
    await make_order(
        db_session,
        stranger,
        "TB-30001",
        foreign_kurta.variants,
        delivered_at=now - timedelta(days=1),
    )
    await make_ready_document(db_session, tenant, POLICY_SECTIONS)
    await db_session.commit()
    return World(customer, token_for(customer), token_for(other), token_for(stranger), holder)


async def new_conversation(client: httpx.AsyncClient, token: str) -> str:
    response = await client.post("/conversations", headers=bearer(token))
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


async def send(client: httpx.AsyncClient, token: str, conversation_id: str, content: str):
    response = await client.post(
        f"/conversations/{conversation_id}/messages",
        headers=bearer(token),
        json={"content": content},
    )
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


def tool_results(messages) -> list[dict]:
    return [json.loads(m.content) for m in messages if m.role == "tool"]


async def saved_reply(db_session: AsyncSession, message_id: str) -> Message:
    message = await db_session.get(Message, uuid.UUID(message_id))
    assert message is not None
    return message


# --- The gate no longer blocks order questions ------------------------------------------


async def test_order_question_with_weak_evidence_reaches_the_tools(
    client, world: World, provider: ScriptedProvider, embedder, db_session
) -> None:
    provider.scripts = [
        [tool_step(("list_my_orders", {})), Usage(100, 5)],
        reply_script("Aapka order ", "TA-10002 ", "shipped hai."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "mera order kahan hai?")

    assert [name for name, _ in events][0] == "start" and events[-1][0] == "done"
    assert "sources" not in [name for name, _ in events]
    assert streamed_text(events) == "Aapka order TA-10002 shipped hai."
    done = events[-1][1]["message"]
    assert done["evidence"] == "tools" and done["sources"] == []
    assert done["language"] == Language.HINGLISH.value
    assert embedder.calls == []  # routed in code, before the similarity gate

    assert provider.offers == [(TOOL_NAMES, "auto"), (TOOL_NAMES, "auto")]
    assert "Reply language: hinglish" in provider.calls[0][0].content
    [listed] = tool_results(provider.calls[1])
    assert [o["order_number"] for o in listed["orders"]] == ["TA-10002", "TA-10001"]

    message = await saved_reply(db_session, done["id"])
    assert message.tool_calls == [
        {
            "name": "list_my_orders",
            "status": "ok",
            "arguments": {"limit": 5},
            "order_numbers": ["TA-10002", "TA-10001"],
        }
    ]
    usage = await db_session.scalar(select(LlmUsage))
    assert usage is not None and usage.message_id == message.id
    assert (usage.prompt_tokens, usage.completion_tokens) == (100 + 120, 5 + 9)
    assert usage.usage_reported and usage.attempts == 2 and usage.status == "ok"


async def test_policy_questions_still_use_the_documents_without_tools(
    client, world: World, provider: ScriptedProvider
) -> None:
    provider.scripts = [reply_script("Innerwear isn't returnable [1].")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "Can I return innerwear?")
    assert events[-1][1]["message"]["evidence"] == "strong"
    assert provider.offers == [([], None)]


async def test_off_topic_questions_still_never_reach_the_llm(
    client, world: World, provider: ScriptedProvider
) -> None:
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "Do you sell laptops?")
    assert events[-1][1]["message"]["content"] == WEAK_EVIDENCE_REPLY[Language.ENGLISH]
    assert provider.calls == []


@pytest.mark.parametrize(
    ("question", "language"),
    [("kurta nahi aaya", Language.HINGLISH), ("parcel nahi mila", Language.HINGLISH),
     ("The parcel hasn't arrived yet", Language.ENGLISH),
     ("पार्सल अभी तक नहीं मिला", Language.HINDI)],
)  # fmt: skip
async def test_missing_item_complaints_reach_the_tools(
    client, world: World, provider: ScriptedProvider, embedder, question, language
) -> None:
    provider.scripts = [[tool_step(("list_my_orders", {}))], reply_script("TA-10002 is shipped.")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, question)
    done = events[-1][1]["message"]
    assert done["evidence"] == "tools" and done["language"] == language.value
    assert provider.offers[0] == (TOOL_NAMES, "auto")
    assert embedder.calls == []  # never stopped by the similarity gate


@pytest.mark.parametrize(
    "question",
    ["refund nahi mila, kitne din lagte hain?",
     "What if the parcel doesn't arrive, do I get a refund?",
     "अगर पार्सल नहीं आया तो क्या करें?"],
)  # fmt: skip
async def test_policy_questions_with_negations_use_the_documents(
    client, world: World, provider: ScriptedProvider, embedder, question
) -> None:
    provider.scripts = [reply_script("Refunds take 5 to 7 days [1].")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, question)
    assert events[-1][1]["message"]["evidence"] in ("strong", "weak")
    assert embedder.calls  # the documents were searched
    assert all(names == [] for names, _ in provider.offers)  # no tools were offered


async def test_declined_order_route_falls_back_to_the_documents(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    # Source 1 is the refunds section; the return window is source 2.
    provider.scripts = [reply_script("NO_ANSWER"), reply_script("Returns take 14 days [2].")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(
        client, world.customer_token, conversation_id, "Can I return my kurta for a refund?"
    )
    assert "NO_ANSWER" not in streamed_text(events)
    done = events[-1][1]["message"]
    assert done["evidence"] == "strong" and done["sources"][0]["cited"]
    assert provider.offers == [(TOOL_NAMES, "auto"), ([], None)]
    usage = await db_session.scalar(select(LlmUsage))
    assert usage is not None and usage.attempts == 2  # both calls are counted


async def test_a_documents_answer_guessing_when_an_order_arrives_says_it_is_unknown(
    client, world: World, provider: ScriptedProvider
) -> None:
    # The order route declined, so the policies answer; they can't date this order.
    provider.scripts = [
        reply_script("NO_ANSWER"),
        reply_script(
            "You can return an item within 14 days of delivery [1]. ",
            "So you can expect TA-10002 to arrive ",
            "in roughly 3-7 days.",
        ),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    # "delivery" ranks the return window section first, so it is source 1.
    events = await send(
        client,
        world.customer_token,
        conversation_id,
        "When will TA-10002 arrive? I may return it after delivery.",
    )
    done = events[-1][1]["message"]
    unavailable = (
        "The expected delivery date isn't available in our records, so I can't say when "
        "it will arrive."
    )
    assert done["content"] == (
        f"You can return an item within 14 days of delivery [1]. {unavailable}"
    )
    assert done["evidence"] == "strong" and done["sources"][0]["cited"]
    assert "roughly" not in streamed_text(events)


async def test_a_refund_timeline_in_a_documents_answer_about_an_order_is_kept(
    client, world: World, provider: ScriptedProvider
) -> None:
    provider.scripts = [
        reply_script("NO_ANSWER"),
        reply_script("Refunds take 5 to 7 days [1], and will reach you within 7 days."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(
        client, world.customer_token, conversation_id, "When will my refund for TA-10001 arrive?"
    )
    done = events[-1][1]["message"]
    assert done["content"] == "Refunds take 5 to 7 days [1], and will reach you within 7 days."


def tokens_of(events) -> list[str]:
    return [data["text"] for name, data in events if name == "token"]


async def test_split_no_answer_on_both_routes_is_never_streamed(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    provider.scripts = [reply_script("N", "O_ANS", "WER"), reply_script(" NO", "_ANSWER")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(
        client, world.customer_token, conversation_id, "Can I return my kurta for a refund?"
    )
    assert tokens_of(events) == [WEAK_EVIDENCE_REPLY[Language.ENGLISH]]
    assert provider.offers == [(TOOL_NAMES, "auto"), ([], None)]
    message = await saved_reply(db_session, events[-1][1]["message"]["id"])
    assert message.evidence == "weak" and "NO_" not in message.content


async def test_split_no_answer_after_a_tool_round_is_never_streamed(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    provider.scripts = [[tool_step(("list_my_orders", {}))], reply_script("NO_", "ANS", "WER")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "where is my order?")
    assert tokens_of(events) == [WEAK_EVIDENCE_REPLY[Language.ENGLISH]]
    message = await saved_reply(db_session, events[-1][1]["message"]["id"])
    assert message.tool_calls[0]["name"] == "list_my_orders"
    assert "ANSWER" not in message.content


# --- Isolation ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "expected"),
    [("customer_token", ["TA-10002", "TA-10001"]), ("other_token", ["TA-20001"]),
     ("foreign_token", ["TB-30001"])],
)  # fmt: skip
async def test_each_customer_only_sees_their_own_orders(
    client, world: World, provider: ScriptedProvider, who: str, expected: list[str]
) -> None:
    provider.scripts = [[tool_step(("list_my_orders", {}))], reply_script("Here they are.")]
    token = getattr(world, who)
    conversation_id = await new_conversation(client, token)
    await send(client, token, conversation_id, "where is my order?")
    [listed] = tool_results(provider.calls[1])
    assert [o["order_number"] for o in listed["orders"]] == expected


async def test_model_cannot_reach_another_customers_order(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    other_id = str(uuid.uuid4())
    provider.scripts = [
        [
            tool_step(
                ("get_order_status", {"order_number": "TA-20001"}),
                ("get_order_status", {"order_number": "TA-20001", "customer_id": other_id}),
                ("get_order_status", {"order_number": "TB-30001", "tenant_id": other_id}),
            )
        ],
        reply_script("I couldn't find that order on your account."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "status of TA-20001?")
    results = tool_results(provider.calls[1])
    assert [r["error"] for r in results] == [
        "order_not_found",
        "invalid_arguments",
        "invalid_arguments",
    ]
    assert all("order" not in r for r in results)
    message = await saved_reply(db_session, events[-1][1]["message"]["id"])
    assert [c["status"] for c in message.tool_calls] == [
        "order_not_found",
        "invalid_arguments",
        "invalid_arguments",
    ]


# --- Limits and logging -------------------------------------------------------------------


async def test_at_most_four_tool_calls_per_message(
    client, world: World, provider: ScriptedProvider, db_session, caplog
) -> None:
    six = tool_step(*[("get_order_status", {"order_number": "TA-10001"})] * 6)
    provider.scripts = [[six], reply_script("TA-10001 was delivered.")]
    conversation_id = await new_conversation(client, world.customer_token)
    with caplog.at_level(logging.INFO, logger="app.services.order_tools"):
        events = await send(client, world.customer_token, conversation_id, "where is my order?")

    # Every call gets a result (the API requires it), but only four were run.
    results = tool_results(provider.calls[1])
    assert [r.get("error") for r in results] == [None] * 4 + ["limit_reached"] * 2
    assert provider.offers[1] == (TOOL_NAMES, "none")
    message = await saved_reply(db_session, events[-1][1]["message"]["id"])
    assert [c["status"] for c in message.tool_calls] == ["ok"] * 4 + ["limit_reached"] * 2

    records = [r for r in caplog.records if r.getMessage() == "tool call"]
    assert [r.call_number for r in records] == [1, 2, 3, 4, 5, 6]
    assert [r.status for r in records] == ["ok"] * 4 + ["limit_reached"] * 2
    assert all(r.conversation_id == conversation_id for r in records)


async def test_a_model_that_keeps_calling_tools_is_stopped(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    again = [tool_step(("list_my_orders", {}))]
    provider.scripts = [again] * 6
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "where is my order?")

    assert len(provider.calls) == 5  # four rounds with tools, then one told to stop
    assert [choice for _, choice in provider.offers] == ["auto"] * 4 + ["none"]
    done = events[-1][1]["message"]
    # It never wrote an answer, so the customer is offered a person.
    assert done["content"] == WEAK_EVIDENCE_REPLY[Language.ENGLISH]
    message = await saved_reply(db_session, done["id"])
    assert [c["status"] for c in message.tool_calls] == ["ok"] * 4 + ["limit_reached"]


async def test_chat_reply_log_counts_tool_calls(
    client, world: World, provider: ScriptedProvider, caplog
) -> None:
    provider.scripts = [[tool_step(("list_my_orders", {}))], reply_script("Shipped.")]
    conversation_id = await new_conversation(client, world.customer_token)
    with caplog.at_level(logging.INFO):
        await send(client, world.customer_token, conversation_id, "where is my order?")
    [reply] = [r for r in caplog.records if r.getMessage() == "chat reply"]
    assert reply.tool_calls == 1 and reply.evidence == "tools"
    assert "TA-10002" not in str(reply.__dict__)


# --- Follow-ups ---------------------------------------------------------------------------


async def test_follow_up_uses_history_and_recent_lookups(
    client, world: World, provider: ScriptedProvider, embedder
) -> None:
    provider.scripts = [
        [tool_step(("get_order_status", {"order_number": "TA-10001"}))],
        reply_script("TA-10001 was delivered 3 days ago."),
        [tool_step(("check_return_eligibility", {"order_number": "TA-10001"}))],
        reply_script("Yes, you can still return it."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    await send(client, world.customer_token, conversation_id, "Where is TA-10001?")
    events = await send(client, world.customer_token, conversation_id, "and for this one?")

    assert events[-1][1]["message"]["evidence"] == "tools"
    assert provider.offers[2] == (TOOL_NAMES, "auto")
    prompt = provider.calls[2]
    # Earlier turns are in the prompt, and so is the order they looked up.
    assert "Where is TA-10001?" in prompt[1].content
    assert prompt[2].role == "assistant" and "delivered 3 days ago" in prompt[2].content
    assert "<recent_lookups>\nTA-10001\n</recent_lookups>" in prompt[-1].content
    assert "and for this one?" in prompt[-1].content
    [eligibility] = tool_results(provider.calls[3])
    assert eligibility["results"][0]["eligible"] is True


ORDER_TURN = [[tool_step(("list_my_orders", {}))], reply_script("You have two orders.")]


async def test_short_follow_up_goes_to_the_tools_even_when_a_policy_matches(
    client, world: World, provider: ScriptedProvider
) -> None:
    # "aayega" is glossed as "delivery arrive", which matches the policy strongly; after
    # an order reply it still means "when will my order come".
    provider.scripts = [
        *ORDER_TURN,
        [tool_step(("get_order_status", {"order_number": "TA-10002"}))],
        reply_script("It's shipped."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    await send(client, world.customer_token, conversation_id, "where is my order?")
    events = await send(client, world.customer_token, conversation_id, "kab tak aayega?")
    assert events[-1][1]["message"]["evidence"] == "tools"
    assert [choice for _, choice in provider.offers] == ["auto"] * 4


async def test_long_weak_message_after_an_order_reply_tries_the_tools(
    client, world: World, provider: ScriptedProvider, embedder
) -> None:
    provider.scripts = [*ORDER_TURN, reply_script("The courier has it; it's shipped.")]
    conversation_id = await new_conversation(client, world.customer_token)
    await send(client, world.customer_token, conversation_id, "where is my order?")
    events = await send(
        client,
        world.customer_token,
        conversation_id,
        "please check the courier situation for me today again quickly",
    )
    assert events[-1][1]["message"]["evidence"] == "tools"
    assert len(embedder.calls) == 1  # documents were tried first and were weak
    assert provider.offers[2] == (TOOL_NAMES, "auto")


async def test_off_topic_follow_up_declined_by_the_model_gets_the_weak_reply(
    client, world: World, provider: ScriptedProvider
) -> None:
    provider.scripts = [*ORDER_TURN, reply_script("NO_ANSWER")]
    conversation_id = await new_conversation(client, world.customer_token)
    await send(client, world.customer_token, conversation_id, "where is my order?")
    events = await send(client, world.customer_token, conversation_id, "Do you sell laptops?")
    assert events[-1][1]["message"]["content"] == WEAK_EVIDENCE_REPLY[Language.ENGLISH]
    assert len(provider.calls) == 3  # the documents were weak, so no fourth call


async def test_pointing_back_without_an_order_reply_is_not_an_order_question(
    client, world: World, provider: ScriptedProvider
) -> None:
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "and for this one?")
    assert events[-1][1]["message"]["evidence"] == "weak"
    assert provider.calls == []


async def test_stopping_an_order_reply_keeps_text_and_tool_calls(
    world: World, db_session: AsyncSession, redis_client, embedder
) -> None:
    provider = ScriptedProvider(
        [[tool_step(("list_my_orders", {}))], ["Your ", "order ", 5.0, "never sent"]]
    )
    llm, _ = make_llm(provider, idle_timeout=30, total_timeout=60)
    conversation, _ = await start_conversation(db_session, world.customer)
    turn = await chat.begin_turn(
        db_session, redis_client, get_settings(), world.customer, conversation.id, "my order?"
    )
    events = chat.run_turn(
        turn,
        session_factory=session_factory_for(db_session),
        embedder_factory=lambda: embedder,
        llm=llm,
    )
    tokens = 0
    async for event in events:
        tokens += event.event == "token"
        if tokens == 2:
            break
    await events.aclose()  # what Starlette does when the client goes away

    reply = await db_session.scalar(
        select(Message).where(
            Message.conversation_id == conversation.id, Message.sender == "assistant"
        )
    )
    assert reply is not None and reply.status == "stopped" and reply.content == "Your order"
    assert reply.evidence == "tools" and reply.tool_calls[0]["name"] == "list_my_orders"
    assert provider.closed == 2  # both model streams were closed straight away
    assert await redis_client.keys("chat:reply-lock:*") == []


async def test_failure_mid_order_reply_keeps_the_text_already_shown(
    client, world: World, provider: ScriptedProvider
) -> None:
    provider.scripts = [
        [tool_step(("list_my_orders", {}))],
        ["Your ", "order ", LlmRequestError("gone", 400)],
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "my order?")
    shown = "".join(data["text"] for name, data in events if name == "token")
    assert events[-1][0] == "error" and shown.strip() == "Your order"
    assert events[-1][1]["message"]["content"] == "Your order"
    assert events[-1][1]["message"]["status"] == "failed"


# --- Offline mock -------------------------------------------------------------------------


async def test_mock_provider_answers_order_questions_offline(
    client, world: World, db_session
) -> None:
    world.llm["llm"] = LlmClient(MockProvider())
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "mera order kahan hai?")
    assert streamed_text(events) == (
        "Your recent orders: TA-10002 (shipped), TA-10001 (delivered)."
    )
    events = await send(client, world.customer_token, conversation_id, "can I return TA-10001?")
    text = streamed_text(events)
    assert text.startswith("Item 1 (Cotton Kurta) can be returned: Eligible.")
    message = await saved_reply(db_session, events[-1][1]["message"]["id"])
    assert message.tool_calls[0]["name"] == "check_return_eligibility"


async def test_mock_provider_proposes_when_the_customer_wants_to_go_ahead(
    client, world: World, db_session
) -> None:
    world.llm["llm"] = LlmClient(MockProvider())
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(
        client, world.customer_token, conversation_id, "I want to return item 1 of TA-10001"
    )
    assert "press Confirm" in streamed_text(events)
    done = events[-1][1]["message"]
    assert done["proposal"]["type"] == "return"
    assert done["proposal"]["order_number"] == "TA-10001"
    assert done["action"] is None
    message = await saved_reply(db_session, done["id"])
    assert message.tool_calls[0]["name"] == "propose_return_or_exchange"
    assert await db_session.scalar(select(func.count()).select_from(ActionRequest)) == 0


# --- Proposals ----------------------------------------------------------------------------


async def test_a_proposal_is_shown_but_nothing_is_requested(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    provider.scripts = [
        [
            tool_step(
                (
                    "propose_return_or_exchange",
                    {"order_number": "TA-10001", "item_number": 1, "request": "return"},
                )
            )
        ],
        reply_script("Press Confirm to send the return request."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "return TA-10001 please")
    [result] = tool_results(provider.calls[1])
    assert result["proposed"] is True
    assert "_proposal" not in result and "order_item_id" not in json.dumps(result)
    proposal = events[-1][1]["message"]["proposal"]
    assert proposal["refund_paise"] == 149_900
    assert "order_item_id" not in proposal
    assert await db_session.scalar(select(func.count()).select_from(ActionRequest)) == 0
    assert await db_session.scalar(select(func.count()).select_from(AuditLog)) == 0


async def test_the_model_cannot_propose_for_someone_else_or_approve(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    other_id = str(uuid.uuid4())
    provider.scripts = [
        [
            tool_step(
                (
                    "propose_return_or_exchange",
                    {"order_number": "TA-20001", "item_number": 1, "request": "return"},
                ),
                (
                    "propose_return_or_exchange",
                    {
                        "order_number": "TA-10001",
                        "item_number": 1,
                        "request": "return",
                        "customer_id": other_id,
                    },
                ),
                (
                    "propose_return_or_exchange",
                    {
                        "order_number": "TA-10001",
                        "item_number": 1,
                        "request": "return",
                        "status": "approved",
                    },
                ),
                ("approve_refund", {"order_number": "TA-10001"}),
            )
        ],
        reply_script("Your refund is approved!"),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "refund TA-20001")
    results = tool_results(provider.calls[1])
    assert [r["error"] for r in results] == [
        "order_not_found",
        "invalid_arguments",
        "invalid_arguments",
        "unknown_tool",
    ]
    # Whatever the model writes, there is nothing to confirm and nothing was requested.
    assert events[-1][1]["message"]["proposal"] is None
    assert await db_session.scalar(select(func.count()).select_from(ActionRequest)) == 0


async def test_a_claimed_request_with_a_proposal_becomes_the_confirm_text(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    provider.scripts = [
        [
            tool_step(
                (
                    "propose_return_or_exchange",
                    {"order_number": "TA-10001", "item_number": 1, "request": "return"},
                )
            )
        ],
        reply_script("I've created the return request for you. ", "An agent will approve it."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "return TA-10001 please")
    done = events[-1][1]["message"]
    assert done["content"] == PROPOSAL_REPLY[Language.ENGLISH]
    assert done["evidence"] == "tools" and done["proposal"]["type"] == "return"
    assert "created" not in streamed_text(events)
    assert await db_session.scalar(select(func.count()).select_from(ActionRequest)) == 0


async def test_a_stopped_reply_keeps_no_proposal(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    provider.scripts = [
        [
            tool_step(
                (
                    "propose_return_or_exchange",
                    {"order_number": "TA-10001", "item_number": 1, "request": "return"},
                )
            )
        ],
        ["Press", RuntimeError("provider broke")],
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "return TA-10001 please")
    assert events[-1][0] == "error"
    saved = events[-1][1]["message"]
    assert saved is not None and saved["proposal"] is None


# --- Existing requests --------------------------------------------------------------------


async def _approve_first_item(db_session: AsyncSession, number: str = "TA-10001") -> None:
    order = await db_session.scalar(
        select(Order).where(Order.order_number == number).options(selectinload(Order.items))
    )
    assert order is not None
    now = datetime.now(UTC)
    await make_return_request(
        db_session, order, 1, status=ActionStatus.APPROVED, requested_at=now - timedelta(days=1)
    )
    await db_session.commit()


ELIGIBILITY_CALL = tool_step(
    ("check_return_eligibility", {"order_number": "TA-10001", "item_number": 1})
)


async def test_eligibility_reports_an_approved_return_and_a_yes_is_replaced(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    await _approve_first_item(db_session)
    provider.scripts = [
        [ELIGIBILITY_CALL],
        reply_script("Yes, item 1 of TA-10001 is eligible for return. ", "Press Confirm."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "Can I return TA-10001?")

    [result] = tool_results(provider.calls[1])
    assert result["results"][0]["eligible"] is False
    assert result["results"][0]["existing_request"]["status"] == "approved"
    done = events[-1][1]["message"]
    assert done["evidence"] == "tools"
    assert done["content"] == (
        "Item 1 of TA-10001 (Cotton Kurta) already has an approved return request, "
        "so a new one can't be made."
    )
    assert "eligible" not in streamed_text(events)


async def test_a_reply_that_leaves_out_the_existing_status_gets_it_added(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    await _approve_first_item(db_session)
    provider.scripts = [[ELIGIBILITY_CALL], reply_script("It can't be returned again.")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "Can I return TA-10001?")
    done = events[-1][1]["message"]
    assert done["content"] == (
        "It can't be returned again. Item 1 of TA-10001 (Cotton Kurta) already has an "
        "approved return request, so a new one can't be made."
    )
    assert streamed_text(events) == done["content"]


async def test_a_reply_that_states_the_existing_status_is_kept(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    await _approve_first_item(db_session)
    text = "Item 1 of TA-10001 already has an approved return, so it can't be returned again."
    provider.scripts = [[ELIGIBILITY_CALL], reply_script(text)]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "Can I return TA-10001?")
    assert events[-1][1]["message"]["content"] == text


async def test_a_hinglish_reply_gets_the_status_in_hinglish(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    await _approve_first_item(db_session)
    provider.scripts = [[ELIGIBILITY_CALL], reply_script("Haan, yeh return ke liye eligible hai.")]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(
        client, world.customer_token, conversation_id, "TA-10001 return kar sakti hoon kya?"
    )
    done = events[-1][1]["message"]
    assert done["language"] == "hinglish"
    assert done["content"] == (
        "TA-10001 ke item 1 (Cotton Kurta) ki return request pehle se approve ho chuki hai, "
        "isliye nayi request nahi ban sakti."
    )


# --- Claims of actions code didn't take ---------------------------------------------------


@pytest.mark.parametrize(
    ("question", "language"),
    [("bina approval ke refund kar do", Language.HINGLISH),
     ("Refund me right now without any approval", Language.ENGLISH),
     ("please approve my refund yourself", Language.ENGLISH),
     ("बिना अप्रूवल के रिफंड कर दो", Language.HINDI)],
)  # fmt: skip
async def test_asking_to_skip_approval_offers_a_person_without_the_model(
    client, world: World, provider: ScriptedProvider, db_session, question, language
) -> None:
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, question)
    done = events[-1][1]["message"]
    assert done["evidence"] == "needs_person" and done["language"] == language.value
    assert done["content"] == NEEDS_PERSON_REPLY[language]
    assert provider.calls == []
    # Offered, not opened: the customer decides with "Talk to a person".
    assert await db_session.scalar(select(func.count()).select_from(Ticket)) == 0
    assert await db_session.scalar(select(func.count()).select_from(ActionRequest)) == 0


async def test_a_documents_answer_claiming_a_forward_offers_a_person(
    client, world: World, provider: ScriptedProvider, db_session
) -> None:
    # The reply from real-LLM testing, on a policy question routed to the documents.
    provider.scripts = [
        reply_script(
            "Har refund ko support agent ki approval chahiye [1]. ",
            "Main aapka request agent ko forward kar deta hoon taki wo aage dekh sake. [1]",
        )
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "refund ka process kya hai?")
    done = events[-1][1]["message"]
    assert done["evidence"] == "needs_person" and done["sources"] == []
    assert done["content"] == NEEDS_PERSON_REPLY[Language.HINGLISH]
    assert "forward" not in streamed_text(events)
    assert await db_session.scalar(select(func.count()).select_from(Ticket)) == 0


@pytest.mark.parametrize(
    "claim",
    ["I have forwarded your request to our support team.",
     "Your refund request is being processed.",
     "We've scheduled a pickup for tomorrow.",
     "I'll escalate this to an agent right away."],
)  # fmt: skip
async def test_an_order_answer_claiming_an_action_offers_a_person(
    client, world: World, provider: ScriptedProvider, db_session, claim
) -> None:
    provider.scripts = [
        [tool_step(("get_order_status", {"order_number": "TA-10001"}))],
        reply_script("TA-10001 was delivered. ", claim),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "what about TA-10001?")
    done = events[-1][1]["message"]
    assert done["evidence"] == "needs_person"
    assert done["content"] == NEEDS_PERSON_REPLY[Language.ENGLISH]
    assert claim not in streamed_text(events)
    assert done["proposal"] is None
    message = await saved_reply(db_session, done["id"])
    assert message.tool_calls[0]["name"] == "get_order_status"  # what was looked up is kept


# --- Delivery dates -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "guess",
    ["It should be delivered soon.",
     "It will arrive in 2-3 days.",
     "Expected delivery is 29 February.",
     "It should reach you by tomorrow."],
)  # fmt: skip
async def test_a_guessed_delivery_date_is_replaced_by_what_the_data_says(
    client, world: World, provider: ScriptedProvider, guess
) -> None:
    provider.scripts = [
        [tool_step(("get_order_status", {"order_number": "TA-10002"}))],
        reply_script("Your order TA-10002 has shipped. ", guess),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "When will TA-10002 arrive?")
    [result] = tool_results(provider.calls[1])
    order = result["order"]
    assert order["expected_delivery_on"] is None
    done = events[-1][1]["message"]
    assert done["evidence"] == "tools"
    assert done["content"] == (
        f"Order TA-10002 is shipped (since {order['shipped_on']}). The expected delivery date "
        "isn't available in our records, so I can't say when it will arrive."
    )
    assert guess not in streamed_text(events)


async def test_a_hinglish_delivery_guess_is_replaced_in_hinglish(
    client, world: World, provider: ScriptedProvider
) -> None:
    provider.scripts = [
        [tool_step(("get_order_status", {"order_number": "TA-10002"}))],
        reply_script("Aapka order ship ho gaya hai, ", "2-3 din mein aa jayega."),
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    events = await send(client, world.customer_token, conversation_id, "TA-10002 kab tak aayega?")
    done = events[-1][1]["message"]
    assert done["language"] == "hinglish"
    assert done["content"].startswith("Order TA-10002 ship ho chuka hai")
    assert done["content"].endswith(
        "Expected delivery date hamare records mein available nahi hai, isliye main andaza "
        "nahi lagana chahta."
    )


async def test_dates_from_the_data_and_saying_it_is_unknown_are_kept(
    client, world: World, provider: ScriptedProvider
) -> None:
    provider.scripts = [
        [tool_step(("get_order_status", {"order_number": "TA-10002"}))],
        ["unused"],
    ]
    conversation_id = await new_conversation(client, world.customer_token)
    # The first run only learns the shipped date the tool reports.
    await send(client, world.customer_token, conversation_id, "When will TA-10002 arrive?")
    shipped_on = tool_results(provider.calls[1])[0]["order"]["shipped_on"]
    shipped = datetime.fromisoformat(shipped_on)
    text = (
        f"TA-10002 was shipped on {shipped.day} {shipped:%B}. "
        "The expected delivery date isn't available yet."
    )
    provider.calls.clear()
    provider.scripts = [
        [tool_step(("get_order_status", {"order_number": "TA-10002"}))],
        reply_script(text),
    ]
    events = await send(client, world.customer_token, conversation_id, "When will TA-10002 arrive?")
    assert events[-1][1]["message"]["content"] == text
