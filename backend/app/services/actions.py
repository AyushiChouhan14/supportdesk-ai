"""Return and exchange requests: customer confirms, agent or admin decides.

- The assistant only proposes (a proposal on its reply). A pending request exists only
  after the customer presses Confirm, which calls ``confirm`` with an idempotency key.
- One active request per order item and one use per idempotency key, both enforced by
  the database; the insert is ON CONFLICT DO NOTHING, so a double click or a retry gets
  the first request back instead of an error or a duplicate.
- ``approve`` locks the request, the order line and the exchange size, then re-decides.
  The return window is judged at ``requested_at``; stock is taken only if it's there.
- Every state change writes an audit row in the same transaction. Repeating a decision
  that was already made changes nothing and writes nothing.
- Refunds are simulated: approving a return records the amount; no money moves.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.actions import (
    IDEMPOTENCY_KEY,
    IDEMPOTENCY_KEY_HEADER,
    ActionStatus,
    ActionType,
    AuditAction,
)
from app.core.chat import Sender
from app.core.errors import ConflictError, NotFoundError, UnprocessableError
from app.core.order_status import OrderStatus
from app.core.returns import check_eligibility, last_return_date, store_date
from app.models import ActionRequest, Conversation, Message, User
from app.repositories import actions as repo
from app.repositories import conversations
from app.schemas.actions import (
    ActionDetail,
    ActionOut,
    ActionPage,
    ActionSummary,
    ActorOut,
    AuditEntryOut,
    StoredProposal,
)
from app.services.item_eligibility import decide_item
from app.services.order_tools import format_inr

logger = logging.getLogger(__name__)

MESSAGE_NOT_FOUND = "Message not found"
REQUEST_NOT_FOUND = "Request not found"
KEY_MISSING = f"An {IDEMPOTENCY_KEY_HEADER} header is required"
KEY_INVALID = f"{IDEMPOTENCY_KEY_HEADER} must be 16 to 128 letters, digits, '-' or '_'"
KEY_REUSED = f"This {IDEMPOTENCY_KEY_HEADER} was already used for a different request"
NOTHING_TO_CONFIRM = "There is no return or exchange to confirm on this message"
PROPOSAL_USED = "This request was already sent"
ALREADY_ACTIVE = "There is already an open request for this item"
ITEM_GONE = "That order item is no longer available"
ALREADY_REJECTED = "This request was already rejected"
ALREADY_APPROVED = "This request was already approved"
OUT_OF_STOCK = "The new size is out of stock. Reject the exchange or wait for stock."


def _now() -> datetime:
    return datetime.now(UTC)


def check_idempotency_key(key: str | None) -> str:
    if key is None or not key.strip():
        raise UnprocessableError(KEY_MISSING)
    key = key.strip()
    if not IDEMPOTENCY_KEY.fullmatch(key):
        raise UnprocessableError(KEY_INVALID)
    return key


# --- Views -------------------------------------------------------------------------------


def _customer_view(row: repo.RequestRow) -> dict[str, Any]:
    request = row.request
    return {
        "id": request.id,
        "type": ActionType(request.type),
        "status": ActionStatus(request.status),
        "message_id": request.message_id,
        "conversation_id": request.conversation_id,
        "order_number": row.order.order_number,
        "product_name": row.product.name,
        "size": row.variant.size,
        "colour": row.variant.colour,
        "quantity": request.quantity,
        "new_size": row.new_variant.size if row.new_variant else None,
        "refund_paise": request.refund_paise,
        "requested_at": request.requested_at,
        "decided_at": request.decided_at,
        "decision_note": request.decision_note,
    }


def _summary(row: repo.RequestRow) -> ActionSummary:
    order = row.order
    delivered = order.delivered_at
    last_day = last_return_date(delivered) if delivered else None
    decider = row.decider
    return ActionSummary(
        **_customer_view(row),
        customer_email=row.customer_email,
        order_status=order.status,
        delivered_at=delivered,
        last_return_date=last_day,
        within_window_when_requested=(
            last_day is not None and store_date(row.request.requested_at) <= last_day
        ),
        new_size_stock=row.new_variant.stock if row.new_variant else None,
        decided_by=(
            ActorOut(id=decider.id, email=decider.email, role=decider.role) if decider else None
        ),
    )


async def _row(
    session: AsyncSession, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> repo.RequestRow:
    found = await repo.row(session, tenant_id, request_id)
    if found is None:
        raise NotFoundError(REQUEST_NOT_FOUND)
    return found


async def _customer_out(session: AsyncSession, request: ActionRequest) -> ActionOut:
    return ActionOut(**_customer_view(await _row(session, request.tenant_id, request.id)))


async def _detail(
    session: AsyncSession, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> ActionDetail:
    found = await _row(session, tenant_id, request_id)
    entries = await repo.history(session, tenant_id, request_id)
    return ActionDetail(
        **_summary(found).model_dump(),
        history=[
            AuditEntryOut(
                action=log.action,
                actor_email=email,
                actor_role=log.actor_role,
                created_at=log.created_at,
            )
            for log, email in entries
        ],
    )


# --- Customer: confirm -------------------------------------------------------------------


async def _replay(
    session: AsyncSession, existing: ActionRequest, message_id: uuid.UUID
) -> ActionOut:
    if existing.message_id != message_id:
        raise UnprocessableError(KEY_REUSED)
    return await _customer_out(session, existing)


async def _replay_or_conflict(
    session: AsyncSession, customer: User, message_id: uuid.UUID, key: str, detail: str
) -> ActionOut:
    """A conflict may be our own double click, committed since we first looked up the
    key: then it's a repeat, not a conflict. Each statement sees newly committed rows."""
    existing = await repo.by_idempotency_key(session, customer.tenant_id, customer.id, key)
    if existing is not None:
        return await _replay(session, existing, message_id)
    raise ConflictError(detail)


async def confirm(
    session: AsyncSession, customer: User, message_id: uuid.UUID, idempotency_key: str
) -> tuple[ActionOut, bool]:
    """Turns the proposal on one of the customer's assistant replies into a pending
    request. Returns (request, created); a repeat with the same key returns the first."""
    tenant_id = customer.tenant_id
    existing = await repo.by_idempotency_key(session, tenant_id, customer.id, idempotency_key)
    if existing is not None:
        return await _replay(session, existing, message_id), False

    message = await conversations.get_message_for_customer(
        session, tenant_id, customer.id, message_id
    )
    if message is None:
        raise NotFoundError(MESSAGE_NOT_FOUND)
    if message.sender != Sender.ASSISTANT or message.proposal is None:
        raise UnprocessableError(NOTHING_TO_CONFIRM)
    try:
        proposal = StoredProposal.model_validate(message.proposal)
    except ValidationError as exc:
        raise UnprocessableError(NOTHING_TO_CONFIRM) from exc
    if await repo.exists_for_message(session, tenant_id, message.id):
        replay = await _replay_or_conflict(
            session, customer, message_id, idempotency_key, PROPOSAL_USED
        )
        return replay, False

    # Everything is read again from the database: the proposal only says which line and
    # which kind of request the customer agreed to.
    found = await repo.item_for_customer(session, tenant_id, customer.id, proposal.order_item_id)
    if found is None:
        raise UnprocessableError(ITEM_GONE)
    order, item = found
    if await repo.active_for_item(session, tenant_id, item.id) is not None:
        replay = await _replay_or_conflict(
            session, customer, message_id, idempotency_key, ALREADY_ACTIVE
        )
        return replay, False
    now = _now()
    decision = await decide_item(
        session,
        tenant_id,
        order,
        item,
        kind=proposal.type,
        new_size=proposal.new_size,
        now=now,
    )
    if not decision.eligibility.eligible:
        raise UnprocessableError(decision.eligibility.explanation)
    new_variant = decision.new_variant
    if proposal.type is ActionType.EXCHANGE and (
        new_variant is None or new_variant.id != proposal.new_variant_id
    ):
        raise UnprocessableError(NOTHING_TO_CONFIRM)

    request_id = await repo.insert_pending(
        session,
        {
            "tenant_id": tenant_id,
            "order_item_id": item.id,
            "requested_by": customer.id,
            "conversation_id": message.conversation_id,
            "message_id": message.id,
            "type": proposal.type.value,
            "quantity": item.quantity,
            "new_variant_id": new_variant.id if new_variant else None,
            "refund_paise": (
                item.price_paise * item.quantity if proposal.type is ActionType.RETURN else None
            ),
            "idempotency_key": idempotency_key,
            "requested_at": now,
            "updated_at": now,
        },
    )
    if request_id is None:
        # Lost a race: the same key (a double click) or another request for the item.
        # Nothing was written, so there is nothing to roll back.
        replay = await _replay_or_conflict(
            session, customer, message_id, idempotency_key, ALREADY_ACTIVE
        )
        return replay, False

    repo.add_audit(
        session,
        tenant_id=tenant_id,
        actor=customer,
        action=AuditAction.REQUEST_CREATED.value,
        request_id=request_id,
        details={
            "type": proposal.type.value,
            "order_number": order.order_number,
            "order_item_id": str(item.id),
            "quantity": item.quantity,
            "new_variant_id": str(new_variant.id) if new_variant else None,
            "refund_paise": item.price_paise * item.quantity
            if proposal.type is ActionType.RETURN
            else None,
            "message_id": str(message.id),
            "days_since_delivery": decision.eligibility.days_since_delivery,
        },
    )
    await session.commit()
    _log("action request created", tenant_id, request_id, customer, proposal.type.value)
    created = await repo.get(session, tenant_id, request_id)
    assert created is not None
    return await _customer_out(session, created), True


# --- Agents and admins -------------------------------------------------------------------


async def list_requests(
    session: AsyncSession,
    agent: User,
    *,
    status: ActionStatus,
    type_: ActionType | None,
    limit: int,
    offset: int,
) -> ActionPage:
    rows, total = await repo.page(
        session, agent.tenant_id, status=status, type_=type_, limit=limit, offset=offset
    )
    return ActionPage(items=[_summary(r) for r in rows], total=total, limit=limit, offset=offset)


async def get_request(session: AsyncSession, agent: User, request_id: uuid.UUID) -> ActionDetail:
    return await _detail(session, agent.tenant_id, request_id)


async def _locked(session: AsyncSession, agent: User, request_id: uuid.UUID) -> ActionRequest:
    request = await repo.get(session, agent.tenant_id, request_id, for_update=True)
    if request is None:
        raise NotFoundError(REQUEST_NOT_FOUND)
    return request


async def approve(session: AsyncSession, agent: User, request_id: uuid.UUID) -> ActionDetail:
    """Approves a pending request. Approving one that is already approved (a double click,
    or two agents at once) changes nothing; one that was rejected is a conflict."""
    tenant_id = agent.tenant_id
    # Lock order: request, then order line and order, then the exchange size. Everything
    # that approves takes them in this order, so two approvals can't deadlock.
    # Paths that raise write nothing; the request's session rolls back when it closes.
    request = await _locked(session, agent, request_id)
    if request.status == ActionStatus.APPROVED:
        await session.commit()  # nothing changed; releases the lock
        return await _detail(session, tenant_id, request_id)
    if request.status == ActionStatus.REJECTED:
        raise ConflictError(ALREADY_REJECTED)

    found = await repo.lock_item(session, tenant_id, request.order_item_id)
    if found is None:  # the line is gone; the request would have gone with it
        raise NotFoundError(REQUEST_NOT_FOUND)
    order, item = found
    variant = await repo.variant_with_product(session, tenant_id, item.variant_id)
    assert variant is not None
    kind = ActionType(request.type)
    new_variant = None
    stock_by_size: dict[str, int] | None = None
    if kind is ActionType.EXCHANGE:
        assert request.new_variant_id is not None
        new_variant = await repo.variant_with_product(
            session, tenant_id, request.new_variant_id, for_update=True
        )
        if (
            new_variant is None
            or new_variant.product_id != variant.product_id
            or new_variant.colour != variant.colour
        ):
            raise ConflictError("The new size no longer matches the item")
        stock_by_size = {new_variant.size: new_variant.stock}

    decision = check_eligibility(
        kind=kind.value,
        order_status=OrderStatus(order.status),
        delivered_at=order.delivered_at,
        category=variant.product.category,
        # When the customer asked, not now: waiting for an agent mustn't close the window.
        now=request.requested_at,
        current_size=variant.size,
        new_size=new_variant.size if new_variant else None,
        stock_by_size=stock_by_size,
        quantity=request.quantity,
    )
    if not decision.eligible:
        raise ConflictError(f"Can't approve: {decision.explanation}")

    details: dict[str, Any] = {"from": request.status, "to": ActionStatus.APPROVED.value}
    if new_variant is not None:
        left = await repo.take_stock(session, tenant_id, new_variant.id, request.quantity)
        if left is None:
            raise ConflictError(OUT_OF_STOCK)
        details |= {
            "variant_id": str(new_variant.id),
            "stock_before": left + request.quantity,
            "stock_after": left,
        }
    else:
        details |= {"refund_paise": request.refund_paise, "refund_simulated": True}

    now = _now()
    request.status = ActionStatus.APPROVED.value
    request.decided_by = agent.id
    request.decided_at = now
    request.updated_at = now
    repo.add_audit(
        session,
        tenant_id=tenant_id,
        actor=agent,
        action=AuditAction.REQUEST_APPROVED.value,
        request_id=request.id,
        details=details,
    )
    await _tell_customer(
        session,
        agent,
        request,
        _approved_text(
            kind,
            variant.product.name,
            variant.size,
            new_variant,
            order.order_number,
            request.refund_paise,
        ),
    )
    await session.commit()
    _log("action request approved", tenant_id, request.id, agent, kind.value)
    return await _detail(session, tenant_id, request.id)


async def reject(
    session: AsyncSession, agent: User, request_id: uuid.UUID, note: str | None
) -> ActionDetail:
    """Rejects a pending request. Rejecting one already rejected changes nothing; one that
    was approved is a conflict (stock may already be reserved)."""
    tenant_id = agent.tenant_id
    request = await _locked(session, agent, request_id)
    if request.status == ActionStatus.REJECTED:
        await session.commit()  # nothing changed; releases the lock
        return await _detail(session, tenant_id, request_id)
    if request.status == ActionStatus.APPROVED:
        raise ConflictError(ALREADY_APPROVED)

    found = await _row(session, tenant_id, request.id)
    now = _now()
    request.status = ActionStatus.REJECTED.value
    request.decided_by = agent.id
    request.decided_at = now
    request.decision_note = note
    request.updated_at = now
    repo.add_audit(
        session,
        tenant_id=tenant_id,
        actor=agent,
        action=AuditAction.REQUEST_REJECTED.value,
        request_id=request.id,
        details={
            "from": ActionStatus.PENDING.value,
            "to": ActionStatus.REJECTED.value,
            "note_given": note is not None,
        },
    )
    kind = ActionType(request.type)
    text = (
        f"Your {kind.value} request for {found.product.name} ({found.variant.size}) from order "
        f"{found.order.order_number} wasn't approved."
    )
    if note:
        text += f" Reason: {note}"
    await _tell_customer(session, agent, request, text)
    await session.commit()
    _log("action request rejected", tenant_id, request.id, agent, kind.value)
    return await _detail(session, tenant_id, request.id)


def _approved_text(
    kind: ActionType,
    product: str,
    size: str,
    new_variant: Any,
    order_number: str,
    refund_paise: int | None,
) -> str:
    if kind is ActionType.EXCHANGE:
        return (
            f"Your exchange of {product} from size {size} to {new_variant.size} on order "
            f"{order_number} is approved. The new size is reserved for you."
        )
    return (
        f"Your return of {product} ({size}) from order {order_number} is approved. "
        f"A refund of {format_inr(refund_paise or 0)} is on its way (simulated in this demo)."
    )


async def _tell_customer(
    session: AsyncSession, agent: User, request: ActionRequest, text: str
) -> None:
    """Posts the decision in the chat the request came from, as the support team."""
    if request.conversation_id is None:
        return
    session.add(
        Message(
            tenant_id=request.tenant_id,
            conversation_id=request.conversation_id,
            sender=Sender.AGENT.value,
            author_id=agent.id,
            content=text,
        )
    )
    await session.execute(
        update(Conversation)
        .where(
            Conversation.tenant_id == request.tenant_id,
            Conversation.id == request.conversation_id,
        )
        .values(updated_at=func.now())
        .execution_options(synchronize_session=False)
    )


def _log(event: str, tenant_id: uuid.UUID, request_id: uuid.UUID, actor: User, kind: str) -> None:
    logger.info(
        event,
        extra={
            "tenant_id": str(tenant_id),
            "action_request_id": str(request_id),
            "actor_id": str(actor.id),
            "actor_role": actor.role,
            "request_type": kind,
        },
    )
