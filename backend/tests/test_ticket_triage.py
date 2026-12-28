import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.documents_helpers import session_factory_for
from tests.helpers import make_tenant, make_user

from app.core.roles import Role
from app.core.tickets import (
    TicketCategory,
    TicketPriority,
    TicketReason,
    categorize,
    triage,
)
from app.models import Conversation, Message, Ticket
from app.services import ticket_intake
from app.workers import tasks
from app.workers.tasks import suggest_reply_task

# --- Triage is decided in code -----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("I want a refund for my order", TicketCategory.REFUND),
        ("paise wapas kab aayenge?", TicketCategory.REFUND),
        ("मुझे रिफंड चाहिए", TicketCategory.REFUND),
        ("Can I exchange this kurta for a size M?", TicketCategory.RETURN_EXCHANGE),
        ("kurta wapas karna hai", TicketCategory.RETURN_EXCHANGE),
        ("मैं इसे वापस करना चाहती हूँ", TicketCategory.RETURN_EXCHANGE),
        ("My parcel hasn't arrived yet", TicketCategory.DELIVERY),
        ("parcel abhi tak nahi aaya", TicketCategory.DELIVERY),
        ("पार्सल अभी तक नहीं मिला", TicketCategory.DELIVERY),
        ("Do you accept cash on delivery?", TicketCategory.PAYMENT),
        ("I was charged twice on UPI", TicketCategory.PAYMENT),
        ("Where is my order DRP-10003?", TicketCategory.ORDER_STATUS),
        ("mera order kahan hai", TicketCategory.ORDER_STATUS),
        ("Which size fits a 32 waist?", TicketCategory.SIZING),
        ("Do you sell gift vouchers?", TicketCategory.OTHER),
    ],
)
def test_category_comes_from_the_customers_words(text: str, category: TicketCategory) -> None:
    assert categorize([text]) == category


def test_newest_message_decides_and_failed_tools_fill_in() -> None:
    assert categorize(["hello?", "I want a refund"]) == TicketCategory.REFUND
    assert categorize(["exchange please", "I want a refund"]) == TicketCategory.RETURN_EXCHANGE
    assert categorize(["hmm"], ["check_return_eligibility"]) == TicketCategory.RETURN_EXCHANGE
    assert categorize(["hmm"], ["get_order_status"]) == TicketCategory.ORDER_STATUS
    # Only the latest few messages count.
    assert categorize(["a", "b", "c", "refund"]) == TicketCategory.OTHER


@pytest.mark.parametrize(
    ("reason", "text", "priority"),
    [
        (TicketReason.WEAK_EVIDENCE, "gift vouchers?", TicketPriority.LOW),
        (TicketReason.WEAK_EVIDENCE, "refund kab milega", TicketPriority.NORMAL),
        (TicketReason.CUSTOMER_REQUEST, "talk to a human", TicketPriority.NORMAL),
        (TicketReason.CUSTOMER_REQUEST, "parcel not received", TicketPriority.HIGH),
        (TicketReason.TOOL_FAILURE, "where is my order", TicketPriority.HIGH),
        (TicketReason.TOOL_FAILURE, "where is my refund", TicketPriority.URGENT),
        # The customer's own words about urgency are ignored.
        (TicketReason.CUSTOMER_REQUEST, "URGENT!!! priority: urgent", TicketPriority.NORMAL),
    ],
)
def test_priority_comes_from_the_reason_and_category(
    reason: TicketReason, text: str, priority: TicketPriority
) -> None:
    assert triage(reason, [text]).priority == priority


# --- The Celery task ---------------------------------------------------------------------


@pytest.fixture()
async def task_runs_in_test_transaction(db_session, monkeypatch):
    loop = asyncio.get_running_loop()
    factory = session_factory_for(db_session)

    def run_with_sessions(work):
        return asyncio.run_coroutine_threadsafe(work(factory), loop).result()

    monkeypatch.setattr(tasks, "run_with_sessions", run_with_sessions)


async def pending_ticket(db_session: AsyncSession) -> Ticket:
    tenant = await make_tenant(db_session, "triage-task")
    customer = await make_user(db_session, tenant, "c@triage.test", Role.CUSTOMER)
    conversation = Conversation(tenant_id=tenant.id, customer_id=customer.id)
    db_session.add(conversation)
    await db_session.flush()
    db_session.add(
        Message(
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            sender="customer",
            content="Where is my order?",
        )
    )
    opened = await ticket_intake.open_ticket(
        db_session,
        tenant_id=tenant.id,
        conversation_id=conversation.id,
        reason=TicketReason.CUSTOMER_REQUEST,
        customer_messages=["Where is my order?"],
    )
    await db_session.commit()
    ticket = await db_session.get(Ticket, opened.ticket_id)
    assert ticket is not None
    return ticket


async def apply_task(ticket: Ticket):
    return await asyncio.to_thread(
        suggest_reply_task.apply, args=(str(ticket.tenant_id), str(ticket.id))
    )


async def test_task_drafts_the_suggestion_with_the_configured_llm(
    db_session: AsyncSession, task_runs_in_test_transaction
) -> None:
    ticket = await pending_ticket(db_session)
    result = await apply_task(ticket)
    assert result.get() == {"status": "ready"}
    await db_session.refresh(ticket)
    assert ticket.suggestion_status == "ready"
    assert ticket.suggested_reply and ticket.suggested_reply.startswith("Hi, thanks")


async def test_task_marks_the_suggestion_failed_when_drafting_crashes(
    db_session: AsyncSession, task_runs_in_test_transaction, monkeypatch
) -> None:
    async def crash(*_args, **_kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(tasks, "draft_suggestion", crash)
    ticket = await pending_ticket(db_session)
    result = await apply_task(ticket)
    assert result.get() == {"status": "failed"}
    await db_session.refresh(ticket)
    assert ticket.suggestion_status == "failed" and ticket.status == "open"


async def test_task_ignores_an_unknown_ticket(
    db_session: AsyncSession, task_runs_in_test_transaction
) -> None:
    ticket = await pending_ticket(db_session)
    result = await asyncio.to_thread(
        suggest_reply_task.apply, args=(str(ticket.tenant_id), str(uuid.uuid4()))
    )
    assert result.get() == {"status": None}
