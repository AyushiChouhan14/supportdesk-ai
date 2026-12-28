"""The agent inbox: list, read, assign, re-triage, reply to and resolve tickets.

Nothing reaches the customer until an agent sends a reply (``reply``). Every agent change
is a compare-and-set on ``version``: a write based on an old version gets 409 instead of
silently overwriting someone else's change.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.chat import ConversationStatus, Sender
from app.core.errors import ConflictError, NotFoundError, ServiceError, UnprocessableError
from app.core.roles import Role
from app.core.tickets import (
    SuggestionStatus,
    TicketCategory,
    TicketPriority,
    TicketReason,
    TicketStatus,
)
from app.models import Conversation, Message, Ticket, User
from app.repositories import tickets as repo
from app.repositories.tickets import TicketFilters, TicketRow
from app.schemas.tickets import (
    AssigneeFilter,
    StaffOut,
    TicketDetail,
    TicketMessageOut,
    TicketPage,
    TicketReplyIn,
    TicketSummary,
    TicketUpdateIn,
)
from app.services.conversations import message_out
from app.services.language import detect_language
from app.services.ticket_intake import SuggestionEnqueue, hand_to_worker

logger = logging.getLogger(__name__)

# Same response for "doesn't exist" and "another store's".
TICKET_NOT_FOUND = "Ticket not found"
STALE_VERSION = "Someone else changed this ticket. Review the latest version and try again."
ALREADY_RESOLVED = "This ticket is already resolved"
ASSIGNED_ELSEWHERE = "This ticket is assigned to another agent. Assign it to yourself to reply."
NOT_STAFF = "Choose an agent or admin from your store"
SUGGESTION_IN_PROGRESS = "A suggested reply is already being drafted"
# A suggestion still pending after this long (worker down, task lost) can be asked for again.
SUGGESTION_STALE_AFTER = timedelta(minutes=3)
PREVIEW_CHARS = 140


def _staff(user: User | None) -> StaffOut | None:
    if user is None:
        return None
    return StaffOut(id=user.id, email=user.email, role=Role(user.role))


def _preview(text: str | None) -> str | None:
    if text is None:
        return None
    line = " ".join(text.split())
    return line if len(line) <= PREVIEW_CHARS else line[: PREVIEW_CHARS - 1].rstrip() + "…"


def _summary(row: TicketRow) -> TicketSummary:
    ticket = row.ticket
    return TicketSummary(
        id=ticket.id,
        conversation_id=ticket.conversation_id,
        conversation_title=row.conversation_title,
        customer_email=row.customer_email,
        status=TicketStatus(ticket.status),
        priority=TicketPriority(ticket.priority),
        category=TicketCategory(ticket.category),
        reason=TicketReason(ticket.reason),
        assignee=_staff(row.assignee),
        preview=_preview(row.preview),
        suggestion_status=SuggestionStatus(ticket.suggestion_status),
        version=ticket.version,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
        replied_at=ticket.replied_at,
        resolved_at=ticket.resolved_at,
    )


async def list_tickets(
    session: AsyncSession,
    agent: User,
    *,
    status: TicketStatus,
    priority: TicketPriority | None,
    category: TicketCategory | None,
    assignee: AssigneeFilter,
    limit: int,
    offset: int,
) -> TicketPage:
    filters = TicketFilters(
        status=status, priority=priority, category=category, assignee=assignee, me=agent.id
    )
    rows, total = await repo.list_page(
        session, agent.tenant_id, filters, limit=limit, offset=offset
    )
    items = [_summary(row) for row in rows]
    return TicketPage(items=items, total=total, limit=limit, offset=offset)


async def _detail(
    session: AsyncSession, tenant_id: uuid.UUID, ticket_id: uuid.UUID
) -> TicketDetail:
    row = await repo.get_row(session, tenant_id, ticket_id)
    if row is None:
        raise NotFoundError(TICKET_NOT_FOUND)
    messages = await repo.messages_with_authors(session, tenant_id, row.ticket.conversation_id)
    return TicketDetail(
        **_summary(row).model_dump(),
        suggested_reply=row.ticket.suggested_reply,
        handoff_requested=row.handoff_requested,
        resolved_by=_staff(row.resolver),
        messages=[
            TicketMessageOut(
                **message_out(
                    message, message.feedback.rating if message.feedback else None
                ).model_dump(),
                author_email=email,
            )
            for message, email in messages
        ],
    )


async def get_ticket(session: AsyncSession, agent: User, ticket_id: uuid.UUID) -> TicketDetail:
    return await _detail(session, agent.tenant_id, ticket_id)


async def assignees(session: AsyncSession, agent: User) -> list[StaffOut]:
    return [
        StaffOut(id=user.id, email=user.email, role=Role(user.role))
        for user in await repo.staff(session, agent.tenant_id)
    ]


async def _refusal(
    session: AsyncSession, agent: User, ticket_id: uuid.UUID, version: int
) -> ServiceError:
    """Why a compare-and-set matched nothing."""
    ticket = await repo.get(session, agent.tenant_id, ticket_id)
    if ticket is None:
        return NotFoundError(TICKET_NOT_FOUND)
    if ticket.version != version:
        return ConflictError(STALE_VERSION)
    if ticket.status == TicketStatus.RESOLVED:
        return ConflictError(ALREADY_RESOLVED)
    return ConflictError(ASSIGNED_ELSEWHERE)


async def update_ticket(
    session: AsyncSession, agent: User, ticket_id: uuid.UUID, body: TicketUpdateIn
) -> TicketDetail:
    changes = body.model_fields_set - {"version"}
    values: dict[str, object] = {}
    if "assigned_to" in changes:
        # Only staff of the agent's own store; the composite key backs this up.
        if body.assigned_to is not None and (
            await repo.get_staff_member(session, agent.tenant_id, body.assigned_to) is None
        ):
            raise UnprocessableError(NOT_STAFF)
        values["assigned_to"] = body.assigned_to
    if body.priority is not None:
        values["priority"] = body.priority.value
    if body.category is not None:
        values["category"] = body.category.value
    if body.status == TicketStatus.RESOLVED:
        values.update(
            status=TicketStatus.RESOLVED.value, resolved_at=func.now(), resolved_by=agent.id
        )

    updated = await repo.compare_and_set(session, agent.tenant_id, ticket_id, body.version, values)
    if updated is None:
        raise await _refusal(session, agent, ticket_id, body.version)
    if body.status == TicketStatus.RESOLVED:
        # The customer can ask for a person again, which opens a new ticket.
        conversation_id = (
            select(Ticket.conversation_id)
            .where(Ticket.tenant_id == agent.tenant_id, Ticket.id == ticket_id)
            .scalar_subquery()
        )
        await session.execute(
            update(Conversation)
            .where(
                Conversation.tenant_id == agent.tenant_id,
                Conversation.id == conversation_id,
                Conversation.status == ConversationStatus.HANDOFF_REQUESTED.value,
            )
            .values(status=ConversationStatus.OPEN.value)
            .execution_options(synchronize_session=False)
        )
    await session.commit()
    logger.info(
        "ticket updated",
        extra={
            "tenant_id": str(agent.tenant_id),
            "ticket_id": str(ticket_id),
            "actor_id": str(agent.id),
            "fields": sorted(changes),
        },
    )
    return await _detail(session, agent.tenant_id, ticket_id)


async def reply(
    session: AsyncSession, agent: User, ticket_id: uuid.UUID, body: TicketReplyIn
) -> TicketDetail:
    """Sends the agent's reply to the customer: the only way an agent message is written.

    Allowed on an open ticket that is unassigned (it becomes the sender's) or assigned to
    the sender, at the version the agent last saw."""
    updated = await repo.compare_and_set(
        session,
        agent.tenant_id,
        ticket_id,
        body.version,
        {"replied_at": func.now(), "assigned_to": func.coalesce(Ticket.assigned_to, agent.id)},
        or_(Ticket.assigned_to.is_(None), Ticket.assigned_to == agent.id),
    )
    if updated is None:
        raise await _refusal(session, agent, ticket_id, body.version)
    ticket = await repo.get(session, agent.tenant_id, ticket_id)
    if ticket is None:
        raise NotFoundError(TICKET_NOT_FOUND)
    session.add(
        Message(
            tenant_id=agent.tenant_id,
            conversation_id=ticket.conversation_id,
            sender=Sender.AGENT.value,
            author_id=agent.id,
            content=body.content,
            language=detect_language(body.content).value,
        )
    )
    await session.execute(
        update(Conversation)
        .where(
            Conversation.tenant_id == agent.tenant_id,
            Conversation.id == ticket.conversation_id,
        )
        .values(updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    logger.info(
        "ticket reply sent",
        extra={
            "tenant_id": str(agent.tenant_id),
            "ticket_id": str(ticket_id),
            "actor_id": str(agent.id),
            "chars": len(body.content),
        },
    )
    return await _detail(session, agent.tenant_id, ticket_id)


async def ask_for_suggestion(
    session: AsyncSession, enqueue: SuggestionEnqueue, agent: User, ticket_id: uuid.UUID
) -> TicketDetail:
    """Drafts a (new) suggested reply. Leaves ``version`` alone: the suggestion is a draft
    agents copy from, not a field they edit on the ticket."""
    ticket = await repo.get(session, agent.tenant_id, ticket_id, for_update=True)
    if ticket is None:
        raise NotFoundError(TICKET_NOT_FOUND)
    if ticket.status == TicketStatus.RESOLVED:
        raise ConflictError(ALREADY_RESOLVED)
    if (
        ticket.suggestion_status == SuggestionStatus.PENDING
        and ticket.suggestion_requested_at is not None
        and ticket.suggestion_requested_at > datetime.now(UTC) - SUGGESTION_STALE_AFTER
    ):
        raise ConflictError(SUGGESTION_IN_PROGRESS)
    await repo.set_fields(
        session,
        agent.tenant_id,
        ticket_id,
        {
            "suggestion_status": SuggestionStatus.PENDING.value,
            "suggestion_requested_at": func.clock_timestamp(),
        },
    )
    await session.commit()
    await hand_to_worker(session, enqueue, agent.tenant_id, ticket_id)
    return await _detail(session, agent.tenant_id, ticket_id)
