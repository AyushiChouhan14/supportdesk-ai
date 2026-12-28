import uuid
from typing import Any

from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.actions import ActionStatus, ActionType
from app.core.chat import RATING_VALUES, ConversationStatus, Rating, Sender
from app.core.errors import NotFoundError, UnprocessableError
from app.core.security import GuestClaims
from app.core.tickets import TicketReason
from app.models import ActionRequest, Conversation, Feedback, Message, User
from app.repositories import actions as actions_repo
from app.repositories import conversations
from app.repositories import tickets as tickets_repo
from app.schemas.actions import MessageActionOut, ProposalOut
from app.schemas.chat import (
    ConversationDetail,
    ConversationOut,
    FeedbackOut,
    MessageOut,
    SourceOut,
)
from app.services.ticket_intake import (
    SuggestionEnqueue,
    hand_to_worker,
    open_ticket,
    recent_customer_messages,
)

# Same response for "doesn't exist", "another customer's" and "another tenant's".
CONVERSATION_NOT_FOUND = "Conversation not found"
MESSAGE_NOT_FOUND = "Message not found"
ONLY_REPLIES_RATED = "Only replies from the assistant can be rated"


def _rating(value: int | None) -> Rating | None:
    for rating, number in RATING_VALUES.items():
        if number == value:
            return rating
    return None


def _sources(raw: list[dict[str, Any]] | None) -> list[SourceOut]:
    return [SourceOut.model_validate(item) for item in raw or []]


def _proposal(raw: dict[str, Any] | None) -> ProposalOut | None:
    return ProposalOut.model_validate(raw) if raw else None


def _action(request: ActionRequest | None) -> MessageActionOut | None:
    if request is None:
        return None
    return MessageActionOut(
        id=request.id,
        type=ActionType(request.type),
        status=ActionStatus(request.status),
        decision_note=request.decision_note,
        requested_at=request.requested_at,
        decided_at=request.decided_at,
    )


def message_out(
    message: Message, rating: int | None = None, action: ActionRequest | None = None
) -> MessageOut:
    return MessageOut(
        id=message.id,
        sender=Sender(message.sender),
        content=message.content,
        status=message.status,
        evidence=message.evidence,
        language=message.language,
        sources=_sources(message.sources),
        rating=_rating(rating),
        created_at=message.created_at,
        proposal=_proposal(message.proposal),
        action=_action(action),
    )


def conversation_out(
    conversation: Conversation, ticket_open: bool = False, action_pending: bool = False
) -> ConversationOut:
    return ConversationOut(
        id=conversation.id,
        title=conversation.title,
        status=ConversationStatus(conversation.status),
        handoff_requested_at=conversation.handoff_requested_at,
        ticket_open=ticket_open,
        action_pending=action_pending,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


async def _with_flags(session: AsyncSession, conversation: Conversation) -> ConversationOut:
    tenant_id, ids = conversation.tenant_id, [conversation.id]
    return conversation_out(
        conversation,
        ticket_open=conversation.id
        in await tickets_repo.open_conversation_ids(session, tenant_id, ids),
        action_pending=conversation.id
        in await actions_repo.pending_conversation_ids(session, tenant_id, ids),
    )


async def _owned(
    session: AsyncSession, customer: User, conversation_id: uuid.UUID, *, for_update: bool = False
) -> Conversation:
    conversation = await conversations.get_for_customer(
        session, customer.tenant_id, customer.id, conversation_id, for_update=for_update
    )
    if conversation is None:
        raise NotFoundError(CONVERSATION_NOT_FOUND)
    return conversation


async def start_conversation(session: AsyncSession, customer: User) -> tuple[ConversationOut, bool]:
    """Returns (conversation, created). Reuses the customer's latest empty conversation, so
    pressing "New chat" twice doesn't leave empty conversations behind."""
    existing = await conversations.latest_empty(session, customer.tenant_id, customer.id)
    if existing is not None:
        return conversation_out(existing), False
    conversation = Conversation(tenant_id=customer.tenant_id, customer_id=customer.id)
    session.add(conversation)
    await session.commit()
    return conversation_out(conversation), True


async def start_guest_conversation(
    session: AsyncSession, guest: GuestClaims
) -> tuple[ConversationOut, bool]:
    """Like ``start_conversation``, for a widget guest."""
    existing = await conversations.latest_empty_for_guest(session, guest.tenant_id, guest.guest_id)
    if existing is not None:
        return conversation_out(existing), False
    conversation = Conversation(tenant_id=guest.tenant_id, guest_id=guest.guest_id)
    session.add(conversation)
    await session.commit()
    return conversation_out(conversation), True


async def get_guest_conversation(
    session: AsyncSession, guest: GuestClaims, conversation_id: uuid.UUID
) -> ConversationDetail:
    """A guest's own conversation. Guests get no tickets, requests or ratings."""
    conversation = await conversations.get_for_guest(
        session, guest.tenant_id, guest.guest_id, conversation_id
    )
    if conversation is None:
        raise NotFoundError(CONVERSATION_NOT_FOUND)
    rows = await conversations.messages(session, guest.tenant_id, conversation.id)
    return ConversationDetail(
        **conversation_out(conversation).model_dump(),
        messages=[message_out(row) for row in rows],
    )


async def list_conversations(session: AsyncSession, customer: User) -> list[ConversationOut]:
    rows = await conversations.list_for_customer(session, customer.tenant_id, customer.id)
    ids = [row.id for row in rows]
    with_ticket = await tickets_repo.open_conversation_ids(session, customer.tenant_id, ids)
    pending = await actions_repo.pending_conversation_ids(session, customer.tenant_id, ids)
    return [conversation_out(row, row.id in with_ticket, row.id in pending) for row in rows]


async def get_conversation(
    session: AsyncSession, customer: User, conversation_id: uuid.UUID
) -> ConversationDetail:
    conversation = await _owned(session, customer, conversation_id)
    rows = await conversations.messages(session, customer.tenant_id, conversation.id)
    requests = await actions_repo.by_messages(
        session, customer.tenant_id, [row.id for row in rows if row.proposal is not None]
    )
    return ConversationDetail(
        **(await _with_flags(session, conversation)).model_dump(),
        messages=[
            message_out(row, row.feedback.rating if row.feedback else None, requests.get(row.id))
            for row in rows
        ],
    )


async def request_handoff(
    session: AsyncSession,
    enqueue_suggestion: SuggestionEnqueue,
    customer: User,
    conversation_id: uuid.UUID,
) -> ConversationOut:
    """Records that the customer wants a person and opens a ticket for the agents (or
    raises the priority of the one already open). Asking again changes nothing."""
    conversation = await _owned(session, customer, conversation_id, for_update=True)
    if conversation.status != ConversationStatus.HANDOFF_REQUESTED:
        conversation.status = ConversationStatus.HANDOFF_REQUESTED.value
        conversation.handoff_requested_at = func.now()
        conversation.updated_at = func.now()
    opened = await open_ticket(
        session,
        tenant_id=customer.tenant_id,
        conversation_id=conversation.id,
        reason=TicketReason.CUSTOMER_REQUEST,
        customer_messages=await recent_customer_messages(
            session, customer.tenant_id, conversation.id
        ),
    )
    await session.commit()
    await session.refresh(conversation)
    if opened.created:
        await hand_to_worker(session, enqueue_suggestion, customer.tenant_id, opened.ticket_id)
    return await _with_flags(session, conversation)


async def _rateable(session: AsyncSession, customer: User, message_id: uuid.UUID) -> Message:
    message = await conversations.get_message_for_customer(
        session, customer.tenant_id, customer.id, message_id
    )
    if message is None:
        raise NotFoundError(MESSAGE_NOT_FOUND)
    if message.sender != Sender.ASSISTANT:
        raise UnprocessableError(ONLY_REPLIES_RATED)
    return message


async def set_feedback(
    session: AsyncSession, customer: User, message_id: uuid.UUID, rating: Rating
) -> FeedbackOut:
    message = await _rateable(session, customer, message_id)
    # An upsert, so two quick clicks can't race into the unique constraint.
    stmt = insert(Feedback).values(
        tenant_id=customer.tenant_id, message_id=message.id, rating=RATING_VALUES[rating]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Feedback.tenant_id, Feedback.message_id],
        set_={"rating": stmt.excluded.rating, "updated_at": func.now()},
    )
    await session.execute(stmt)
    await session.commit()
    return FeedbackOut(message_id=message.id, rating=rating)


async def clear_feedback(session: AsyncSession, customer: User, message_id: uuid.UUID) -> None:
    message = await _rateable(session, customer, message_id)
    await session.execute(
        delete(Feedback).where(
            Feedback.tenant_id == customer.tenant_id, Feedback.message_id == message.id
        )
    )
    await session.commit()
