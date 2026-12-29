"""Opening tickets from the chat, and drafting their suggested replies.

A ticket opens when the customer asks for a person, when the assistant has no good answer
(weak evidence) or when an order lookup fails. Category and priority come from code
(app.core.tickets). The LLM only drafts a suggested reply, in a Celery task after the
ticket is committed, so a ticket opens even if the model or the broker is down. The draft
is never sent by itself: only an agent's reply (app.services.tickets.reply) reaches the
customer.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import anyio
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.chat import MAX_MESSAGE_CHARS, Language, MessageStatus, Sender
from app.core.errors import RateLimitedError, ServiceUnavailableError
from app.core.tickets import (
    SuggestionStatus,
    TicketCategory,
    TicketPriority,
    TicketReason,
    TicketStatus,
    higher_priority,
    stronger_reason,
    triage,
)
from app.llm.client import CallStats, LlmClient
from app.llm.prompts import NO_ANSWER, HistoryTurn, build_suggestion_messages
from app.llm.providers import LlmError
from app.models import LlmUsage, LlmUsageKind, Message, Tenant, Ticket
from app.repositories import conversations
from app.repositories import tickets as repo
from app.services.ingestion import SessionFactory
from app.services.language import detect_language
from app.services.llm_budget import TokenReservation

logger = logging.getLogger(__name__)

SuggestionEnqueue = Callable[[uuid.UUID, uuid.UUID], None]
# Reserves a store's tokens for one draft (llm_budget.reserve with Redis and settings bound).
BudgetReserver = Callable[[uuid.UUID], Awaitable[TokenReservation]]

TRIAGE_CUSTOMER_MESSAGES = 3


@dataclass(frozen=True)
class OpenedTicket:
    ticket_id: uuid.UUID
    created: bool


async def open_ticket(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    reason: TicketReason,
    customer_messages: Sequence[str],
    failed_tools: Sequence[str] = (),
) -> OpenedTicket:
    """Opens a ticket for the conversation, or raises the open one's priority (and keeps
    the most pressing reason) if there already is one. Doesn't commit.

    ``customer_messages`` are newest first."""
    found = triage(reason, customer_messages, failed_tools)
    # Two tries: the open ticket can be resolved between the insert and the select.
    for _ in range(2):
        ticket_id = await repo.insert_open(
            session,
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            reason=reason,
            category=found.category,
            priority=found.priority,
        )
        if ticket_id is not None:
            logger.info(
                "ticket opened",
                extra={
                    "tenant_id": str(tenant_id),
                    "ticket_id": str(ticket_id),
                    "conversation_id": str(conversation_id),
                    "reason": reason.value,
                    "category": found.category.value,
                    "priority": found.priority.value,
                },
            )
            return OpenedTicket(ticket_id, True)
        existing = await repo.get_open_for_conversation(
            session, tenant_id, conversation_id, for_update=True
        )
        if existing is None:
            continue
        changes: dict[str, str] = {}
        priority = higher_priority(TicketPriority(existing.priority), found.priority)
        if priority != existing.priority:
            changes["priority"] = priority.value
        if existing.category == TicketCategory.OTHER and found.category != TicketCategory.OTHER:
            changes["category"] = found.category.value
        stronger = stronger_reason(TicketReason(existing.reason), reason)
        if stronger != existing.reason:
            changes["reason"] = stronger.value
        if changes:
            # A real change agents can see, so it moves the version like theirs do.
            await repo.set_fields(
                session,
                tenant_id,
                existing.id,
                {**changes, "version": Ticket.version + 1, "updated_at": func.now()},
            )
        return OpenedTicket(existing.id, False)
    raise RuntimeError("could not open or find a ticket")


async def recent_customer_messages(
    session: AsyncSession, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> list[str]:
    """The customer's latest messages, newest first, for triage."""
    rows = await session.scalars(
        select(Message.content)
        .where(
            Message.tenant_id == tenant_id,
            Message.conversation_id == conversation_id,
            Message.sender == Sender.CUSTOMER.value,
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(TRIAGE_CUSTOMER_MESSAGES)
    )
    return list(rows)


async def hand_to_worker(
    session: AsyncSession, enqueue: SuggestionEnqueue, tenant_id: uuid.UUID, ticket_id: uuid.UUID
) -> None:
    """Queues the suggested reply for a committed ticket. If the broker is down, marks the
    suggestion failed so an agent can ask again; the ticket itself is already saved."""
    try:
        await anyio.to_thread.run_sync(enqueue, tenant_id, ticket_id)
    except Exception as exc:
        logger.warning(
            "could not enqueue ticket suggestion",
            extra={"ticket_id": str(ticket_id), "error_type": type(exc).__name__},
        )
        await repo.set_fields(
            session, tenant_id, ticket_id, {"suggestion_status": SuggestionStatus.FAILED.value}
        )
        await session.commit()


def _clean_suggestion(text: str) -> str:
    text = text.strip()
    if text.startswith(NO_ANSWER):
        return ""
    if len(text) > MAX_MESSAGE_CHARS:
        cut = text[:MAX_MESSAGE_CHARS]
        text = cut[: cut.rfind(" ")] if " " in cut else cut
    return text.strip()


def _transcript(rows: Sequence[Message]) -> list[HistoryTurn]:
    return [
        HistoryTurn(row.sender, row.content)
        for row in rows
        if row.content and (row.sender != Sender.ASSISTANT or row.status == MessageStatus.COMPLETE)
    ]


async def draft_suggestion(
    session_factory: SessionFactory,
    llm: LlmClient,
    tenant_id: uuid.UUID,
    ticket_id: uuid.UUID,
    reserve: BudgetReserver | None = None,
) -> SuggestionStatus | None:
    """Drafts the suggested reply for a pending ticket. Returns the new status, or None if
    there was nothing to do (ticket gone, resolved or no longer pending).

    No database connection is held while the model writes. The result is only saved if
    the ticket is still waiting for this same request, so a late or repeated task can't
    overwrite a newer suggestion."""
    async with session_factory() as session:
        ticket = await repo.get(session, tenant_id, ticket_id)
        if (
            ticket is None
            or ticket.status != TicketStatus.OPEN
            or ticket.suggestion_status != SuggestionStatus.PENDING
        ):
            return None
        rows = await conversations.messages(session, tenant_id, ticket.conversation_id)
        store_name = await session.scalar(select(Tenant.name).where(Tenant.id == tenant_id))
        conversation_id = ticket.conversation_id
        requested_at = ticket.suggestion_requested_at
        category, reason = ticket.category, ticket.reason

    transcript = _transcript(rows)
    last_customer = next(
        (turn.content for turn in reversed(transcript) if turn.sender == Sender.CUSTOMER), None
    )
    language = detect_language(last_customer) if last_customer else Language.ENGLISH
    messages = build_suggestion_messages(
        store_name=store_name or "our store",
        language=language,
        category=category,
        reason=reason,
        transcript=transcript,
    )
    stats = CallStats()
    text = ""
    try:
        # Over the day's budget (or Redis down): no draft; an agent can ask again later.
        budget = await reserve(tenant_id) if reserve is not None else None
    except (RateLimitedError, ServiceUnavailableError) as exc:
        logger.warning("ticket suggestion skipped", extra={"reason": exc.detail})
        budget = None
    else:
        try:
            async for item in llm.stream(messages, stats):
                if isinstance(item, str):
                    text += item
        except LlmError as exc:
            logger.warning("ticket suggestion failed", extra={"error_type": type(exc).__name__})
            text = ""
        finally:
            if budget is not None:
                with anyio.CancelScope(shield=True):
                    await budget.settle(stats.total_tokens if stats.attempts else 0)
    text = _clean_suggestion(text)
    status = SuggestionStatus.READY if text else SuggestionStatus.FAILED
    stats.finish()

    async with session_factory() as session:
        values: dict[str, object] = {"suggestion_status": status.value}
        if text:
            values["suggested_reply"] = text
        await session.execute(
            update(Ticket)
            .where(
                Ticket.tenant_id == tenant_id,
                Ticket.id == ticket_id,
                Ticket.suggestion_status == SuggestionStatus.PENDING.value,
                Ticket.suggestion_requested_at == requested_at,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if stats.attempts:
            session.add(
                LlmUsage(
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    kind=LlmUsageKind.TICKET_SUGGESTION.value,
                    provider=stats.provider,
                    model=stats.model,
                    prompt_tokens=stats.prompt_tokens,
                    completion_tokens=stats.completion_tokens,
                    tokens=stats.total_tokens,
                    usage_reported=stats.usage_reported,
                    latency_ms=stats.latency_ms,
                    first_token_ms=stats.first_token_ms,
                    attempts=stats.attempts,
                    used_fallback=stats.used_fallback,
                    status="ok" if text else "failed",
                )
            )
        await session.commit()
    logger.info(
        "ticket suggestion",
        extra={
            "tenant_id": str(tenant_id),
            "ticket_id": str(ticket_id),
            "status": status.value,
            "provider": stats.provider or None,
            "model": stats.model or None,
            "attempts": stats.attempts,
            "latency_ms": stats.latency_ms,
        },
    )
    return status


async def mark_suggestion_failed(
    session_factory: SessionFactory, tenant_id: uuid.UUID, ticket_id: uuid.UUID
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(Ticket)
            .where(
                Ticket.tenant_id == tenant_id,
                Ticket.id == ticket_id,
                Ticket.suggestion_status == SuggestionStatus.PENDING.value,
            )
            .values(suggestion_status=SuggestionStatus.FAILED.value)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
