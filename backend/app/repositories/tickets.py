import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Select, case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.core.chat import Sender
from app.core.roles import Role
from app.core.tickets import (
    PRIORITY_RANK,
    SuggestionStatus,
    TicketCategory,
    TicketPriority,
    TicketReason,
    TicketStatus,
)
from app.models import Conversation, Message, Ticket, User

STAFF_ROLES = (Role.AGENT.value, Role.ADMIN.value)


async def insert_open(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    reason: TicketReason,
    category: TicketCategory,
    priority: TicketPriority,
) -> uuid.UUID | None:
    """Opens a ticket, or returns None if the conversation already has an open one.

    Relies on the partial unique index, so two requests racing to open a ticket for the
    same conversation can't both succeed."""
    stmt = (
        insert(Ticket)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            status=TicketStatus.OPEN.value,
            priority=priority.value,
            category=category.value,
            reason=reason.value,
            suggestion_status=SuggestionStatus.PENDING.value,
            suggestion_requested_at=func.clock_timestamp(),
            version=1,
        )
        .on_conflict_do_nothing(
            index_elements=[Ticket.tenant_id, Ticket.conversation_id],
            index_where=text("status = 'open'"),
        )
        .returning(Ticket.id)
    )
    return await session.scalar(stmt)


async def get(
    session: AsyncSession, tenant_id: uuid.UUID, ticket_id: uuid.UUID, *, for_update: bool = False
) -> Ticket | None:
    stmt = (
        select(Ticket)
        .where(Ticket.tenant_id == tenant_id, Ticket.id == ticket_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def get_open_for_conversation(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Ticket | None:
    stmt = (
        select(Ticket)
        .where(
            Ticket.tenant_id == tenant_id,
            Ticket.conversation_id == conversation_id,
            Ticket.status == TicketStatus.OPEN.value,
        )
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def compare_and_set(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    ticket_id: uuid.UUID,
    version: int,
    values: dict[str, Any],
    *conditions: ColumnElement[bool],
) -> uuid.UUID | None:
    """Applies ``values`` and bumps the version, only if the ticket is still open, still at
    ``version`` and meets ``conditions``. Returns None if nothing matched."""
    stmt = (
        update(Ticket)
        .where(
            Ticket.tenant_id == tenant_id,
            Ticket.id == ticket_id,
            Ticket.version == version,
            Ticket.status == TicketStatus.OPEN.value,
            *conditions,
        )
        .values(**values, version=Ticket.version + 1, updated_at=func.now())
        .returning(Ticket.id)
        .execution_options(synchronize_session=False)
    )
    return await session.scalar(stmt)


async def set_fields(
    session: AsyncSession, tenant_id: uuid.UUID, ticket_id: uuid.UUID, values: dict[str, Any]
) -> None:
    await session.execute(
        update(Ticket)
        .where(Ticket.tenant_id == tenant_id, Ticket.id == ticket_id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )


async def open_conversation_ids(
    session: AsyncSession, tenant_id: uuid.UUID, conversation_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    ids = list(conversation_ids)
    if not ids:
        return set()
    rows = await session.scalars(
        select(Ticket.conversation_id).where(
            Ticket.tenant_id == tenant_id,
            Ticket.conversation_id.in_(ids),
            Ticket.status == TicketStatus.OPEN.value,
        )
    )
    return set(rows)


async def staff(session: AsyncSession, tenant_id: uuid.UUID) -> Sequence[User]:
    result = await session.scalars(
        select(User)
        .where(User.tenant_id == tenant_id, User.role.in_(STAFF_ROLES))
        .order_by(User.email)
    )
    return result.all()


async def get_staff_member(
    session: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> User | None:
    return await session.scalar(
        select(User).where(
            User.tenant_id == tenant_id, User.id == user_id, User.role.in_(STAFF_ROLES)
        )
    )


@dataclass(frozen=True)
class TicketFilters:
    status: TicketStatus = TicketStatus.OPEN
    priority: TicketPriority | None = None
    category: TicketCategory | None = None
    # "me" needs ``me``; "unassigned" means nobody; "any" means no filter.
    assignee: str = "any"
    me: uuid.UUID | None = None


@dataclass(frozen=True)
class TicketRow:
    ticket: Ticket
    conversation_title: str | None
    handoff_requested: bool
    customer_email: str
    assignee: User | None
    resolver: User | None
    preview: str | None


def _rows_query(tenant_id: uuid.UUID) -> Select[Any]:
    customer = aliased(User, name="customer")
    assignee = aliased(User, name="assignee")
    resolver = aliased(User, name="resolver")
    preview = (
        select(Message.content)
        .where(
            Message.tenant_id == Ticket.tenant_id,
            Message.conversation_id == Ticket.conversation_id,
            Message.sender == Sender.CUSTOMER.value,
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
        .correlate(Ticket)
        .scalar_subquery()
    )
    stmt = (
        select(
            Ticket,
            Conversation.title,
            Conversation.status,
            customer.email,
            assignee,
            resolver,
            preview,
        )
        .join(
            Conversation,
            (Conversation.tenant_id == Ticket.tenant_id)
            & (Conversation.id == Ticket.conversation_id),
        )
        .join(
            customer,
            (customer.tenant_id == Conversation.tenant_id)
            & (customer.id == Conversation.customer_id),
        )
        .outerjoin(
            assignee,
            (assignee.tenant_id == Ticket.tenant_id) & (assignee.id == Ticket.assigned_to),
        )
        .outerjoin(
            resolver,
            (resolver.tenant_id == Ticket.tenant_id) & (resolver.id == Ticket.resolved_by),
        )
        .where(Ticket.tenant_id == tenant_id, Conversation.tenant_id == tenant_id)
        .execution_options(populate_existing=True)
    )
    return stmt


def _row(result: Any) -> TicketRow:
    ticket, title, conversation_status, email, assignee, resolver, preview = result
    return TicketRow(
        ticket=ticket,
        conversation_title=title,
        handoff_requested=conversation_status == "handoff_requested",
        customer_email=email,
        assignee=assignee,
        resolver=resolver,
        preview=preview,
    )


def _filters(filters: TicketFilters) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [Ticket.status == filters.status.value]
    if filters.priority is not None:
        conditions.append(Ticket.priority == filters.priority.value)
    if filters.category is not None:
        conditions.append(Ticket.category == filters.category.value)
    if filters.assignee == "me" and filters.me is not None:
        conditions.append(Ticket.assigned_to == filters.me)
    elif filters.assignee == "unassigned":
        conditions.append(Ticket.assigned_to.is_(None))
    return conditions


_PRIORITY_ORDER = case(
    {priority.value: rank for priority, rank in PRIORITY_RANK.items()}, value=Ticket.priority
)


async def list_page(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    filters: TicketFilters,
    *,
    limit: int,
    offset: int,
) -> tuple[list[TicketRow], int]:
    conditions = _filters(filters)
    if filters.status == TicketStatus.OPEN:
        # Most pressing first, then whoever has waited longest.
        order = (_PRIORITY_ORDER.desc(), Ticket.created_at, Ticket.id)
    else:
        order = (Ticket.resolved_at.desc(), Ticket.id)
    stmt = _rows_query(tenant_id).where(*conditions).order_by(*order).limit(limit).offset(offset)
    rows = [_row(result) for result in (await session.execute(stmt)).all()]
    total = await session.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.tenant_id == tenant_id, *conditions)
    )
    return rows, total or 0


async def get_row(
    session: AsyncSession, tenant_id: uuid.UUID, ticket_id: uuid.UUID
) -> TicketRow | None:
    result = (await session.execute(_rows_query(tenant_id).where(Ticket.id == ticket_id))).first()
    return _row(result) if result is not None else None


async def messages_with_authors(
    session: AsyncSession, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> list[tuple[Message, str | None]]:
    author = aliased(User, name="author")
    stmt = (
        select(Message, author.email)
        .outerjoin(
            author, (author.tenant_id == Message.tenant_id) & (author.id == Message.author_id)
        )
        .where(Message.tenant_id == tenant_id, Message.conversation_id == conversation_id)
        .options(selectinload(Message.feedback))
        .order_by(Message.created_at, Message.id)
        .execution_options(populate_existing=True)
    )
    return [(message, email) for message, email in (await session.execute(stmt)).all()]
