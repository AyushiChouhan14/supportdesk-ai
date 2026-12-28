import uuid

from sqlalchemy import ColumnElement, Select, delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Conversation, Feedback, Message


async def list_for_customer(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID, limit: int = 50
) -> list[Conversation]:
    stmt = (
        select(Conversation)
        .where(Conversation.tenant_id == tenant_id, Conversation.customer_id == customer_id)
        .order_by(Conversation.updated_at.desc(), Conversation.id)
        .limit(limit)
    )
    return list(await session.scalars(stmt))


async def get_for_customer(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    customer_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Conversation | None:
    stmt = select(Conversation).where(
        Conversation.tenant_id == tenant_id,
        Conversation.customer_id == customer_id,
        Conversation.id == conversation_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def get_for_guest(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    guest_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Conversation | None:
    stmt = select(Conversation).where(
        Conversation.tenant_id == tenant_id,
        Conversation.guest_id == guest_id,
        Conversation.id == conversation_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


def _latest_empty(tenant_id: uuid.UUID, *owner: ColumnElement[bool]) -> Select[tuple[Conversation]]:
    has_messages = exists().where(
        Message.tenant_id == Conversation.tenant_id,
        Message.conversation_id == Conversation.id,
    )
    return (
        select(Conversation)
        .where(Conversation.tenant_id == tenant_id, *owner, ~has_messages)
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )


async def latest_empty(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID
) -> Conversation | None:
    return await session.scalar(_latest_empty(tenant_id, Conversation.customer_id == customer_id))


async def latest_empty_for_guest(
    session: AsyncSession, tenant_id: uuid.UUID, guest_id: uuid.UUID
) -> Conversation | None:
    return await session.scalar(_latest_empty(tenant_id, Conversation.guest_id == guest_id))


async def messages(
    session: AsyncSession, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> list[Message]:
    stmt = (
        select(Message)
        .where(Message.tenant_id == tenant_id, Message.conversation_id == conversation_id)
        .options(selectinload(Message.feedback))
        .order_by(Message.created_at, Message.id)
    )
    return list(await session.scalars(stmt))


async def delete_messages(
    session: AsyncSession, tenant_id: uuid.UUID, message_ids: list[uuid.UUID]
) -> None:
    if message_ids:
        await session.execute(
            delete(Message).where(Message.tenant_id == tenant_id, Message.id.in_(message_ids))
        )


async def get_message_for_customer(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID, message_id: uuid.UUID
) -> Message | None:
    stmt = (
        select(Message)
        .join(
            Conversation,
            (Conversation.tenant_id == Message.tenant_id)
            & (Conversation.id == Message.conversation_id),
        )
        .where(
            Message.tenant_id == tenant_id,
            Message.id == message_id,
            Conversation.tenant_id == tenant_id,
            Conversation.customer_id == customer_id,
        )
        .options(selectinload(Message.feedback))
    )
    return await session.scalar(stmt)


async def get_feedback(
    session: AsyncSession, tenant_id: uuid.UUID, message_id: uuid.UUID
) -> Feedback | None:
    return await session.scalar(
        select(Feedback).where(Feedback.tenant_id == tenant_id, Feedback.message_id == message_id)
    )
