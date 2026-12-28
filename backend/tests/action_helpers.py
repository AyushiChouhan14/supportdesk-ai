import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.chat import Evidence, Language, Sender
from app.core.security import create_access_token
from app.models import Conversation, Message, User
from app.services.order_tools import (
    PROPOSAL_KEY,
    ProposeRequestArgs,
    ToolContext,
    propose_return_or_exchange,
)


def token_for(user: User) -> str:
    return create_access_token(user_id=user.id, tenant_id=user.tenant_id, role=user.role)


def key() -> str:
    return str(uuid.uuid4())


async def propose(
    session: AsyncSession,
    customer: User,
    conversation: Conversation,
    order_number: str,
    item_number: int = 1,
    *,
    request: str = "return",
    new_size: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Runs the real proposal tool as the assistant would, for this customer."""
    ctx = ToolContext(
        tenant_id=customer.tenant_id,
        customer_id=customer.id,
        conversation_id=conversation.id,
        now=now or datetime.now(UTC),
    )
    args = ProposeRequestArgs(
        order_number=order_number, item_number=item_number, request=request, new_size=new_size
    )
    return await propose_return_or_exchange(session, ctx, args)


async def proposal_message(
    session: AsyncSession,
    customer: User,
    conversation: Conversation,
    order_number: str,
    item_number: int = 1,
    *,
    request: str = "return",
    new_size: str | None = None,
    now: datetime | None = None,
) -> Message:
    """An assistant reply carrying the proposal the tool made, as the chat would save it."""
    result = await propose(
        session,
        customer,
        conversation,
        order_number,
        item_number,
        request=request,
        new_size=new_size,
        now=now,
    )
    assert result.get("proposed") is True, result
    message = Message(
        tenant_id=customer.tenant_id,
        conversation_id=conversation.id,
        sender=Sender.ASSISTANT.value,
        content="Check the details and press Confirm.",
        evidence=Evidence.TOOLS.value,
        language=Language.ENGLISH.value,
        proposal=result[PROPOSAL_KEY],
    )
    session.add(message)
    await session.flush()
    return message
