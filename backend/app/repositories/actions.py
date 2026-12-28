import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.core.actions import ACTIVE_STATUSES, ActionStatus, ActionType
from app.models import (
    ActionRequest,
    AuditLog,
    Order,
    OrderItem,
    Product,
    ProductVariant,
    User,
)


async def get(
    session: AsyncSession, tenant_id: uuid.UUID, request_id: uuid.UUID, *, for_update: bool = False
) -> ActionRequest | None:
    stmt = select(ActionRequest).where(
        ActionRequest.tenant_id == tenant_id, ActionRequest.id == request_id
    )
    if for_update:
        # populate_existing: after waiting on the lock, read the committed row, not a copy
        # loaded earlier in this session.
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def by_idempotency_key(
    session: AsyncSession, tenant_id: uuid.UUID, requested_by: uuid.UUID, key: str
) -> ActionRequest | None:
    return await session.scalar(
        select(ActionRequest)
        .where(
            ActionRequest.tenant_id == tenant_id,
            ActionRequest.requested_by == requested_by,
            ActionRequest.idempotency_key == key,
        )
        .execution_options(populate_existing=True)
    )


async def active_for_item(
    session: AsyncSession, tenant_id: uuid.UUID, order_item_id: uuid.UUID
) -> ActionRequest | None:
    return await session.scalar(
        select(ActionRequest).where(
            ActionRequest.tenant_id == tenant_id,
            ActionRequest.order_item_id == order_item_id,
            ActionRequest.status.in_([s.value for s in ACTIVE_STATUSES]),
        )
    )


async def active_for_items(
    session: AsyncSession, tenant_id: uuid.UUID, order_item_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, ActionRequest]:
    """The pending or approved request of each item that has one (at most one per item)."""
    if not order_item_ids:
        return {}
    rows = await session.scalars(
        select(ActionRequest).where(
            ActionRequest.tenant_id == tenant_id,
            ActionRequest.order_item_id.in_(order_item_ids),
            ActionRequest.status.in_([s.value for s in ACTIVE_STATUSES]),
        )
    )
    return {row.order_item_id: row for row in rows}


async def exists_for_message(
    session: AsyncSession, tenant_id: uuid.UUID, message_id: uuid.UUID
) -> bool:
    found = await session.scalar(
        select(ActionRequest.id)
        .where(ActionRequest.tenant_id == tenant_id, ActionRequest.message_id == message_id)
        .limit(1)
    )
    return found is not None


async def insert_pending(session: AsyncSession, values: dict[str, Any]) -> uuid.UUID | None:
    """Inserts a pending request, or nothing if the idempotency key was used already or
    the item already has an active request (both unique in the database). Returns the new
    id, or None when nothing was inserted."""
    stmt = (
        insert(ActionRequest)
        .values(status=ActionStatus.PENDING.value, **values)
        .on_conflict_do_nothing()
        .returning(ActionRequest.id)
    )
    return await session.scalar(stmt)


async def by_messages(
    session: AsyncSession, tenant_id: uuid.UUID, message_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, ActionRequest]:
    """The latest request confirmed from each of these messages."""
    if not message_ids:
        return {}
    rows = await session.scalars(
        select(ActionRequest)
        .where(ActionRequest.tenant_id == tenant_id, ActionRequest.message_id.in_(message_ids))
        .order_by(ActionRequest.requested_at)
    )
    return {row.message_id: row for row in rows if row.message_id is not None}


async def pending_conversation_ids(
    session: AsyncSession, tenant_id: uuid.UUID, conversation_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    if not conversation_ids:
        return set()
    rows = await session.scalars(
        select(ActionRequest.conversation_id)
        .where(
            ActionRequest.tenant_id == tenant_id,
            ActionRequest.conversation_id.in_(conversation_ids),
            ActionRequest.status == ActionStatus.PENDING.value,
        )
        .distinct()
    )
    return {row for row in rows if row is not None}


async def item_for_customer(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID, order_item_id: uuid.UUID
) -> tuple[Order, OrderItem] | None:
    row = (
        await session.execute(
            select(Order, OrderItem)
            .join(
                OrderItem,
                (OrderItem.tenant_id == Order.tenant_id) & (OrderItem.order_id == Order.id),
            )
            .where(
                Order.tenant_id == tenant_id,
                Order.customer_id == customer_id,
                OrderItem.tenant_id == tenant_id,
                OrderItem.id == order_item_id,
            )
            .options(selectinload(OrderItem.variant).selectinload(ProductVariant.product))
        )
    ).first()
    return (row[0], row[1]) if row else None


async def lock_item(
    session: AsyncSession, tenant_id: uuid.UUID, order_item_id: uuid.UUID
) -> tuple[Order, OrderItem] | None:
    """Locks the order line and its order for an approval."""
    row = (
        await session.execute(
            select(Order, OrderItem)
            .join(
                OrderItem,
                (OrderItem.tenant_id == Order.tenant_id) & (OrderItem.order_id == Order.id),
            )
            .where(
                Order.tenant_id == tenant_id,
                OrderItem.tenant_id == tenant_id,
                OrderItem.id == order_item_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def variant_with_product(
    session: AsyncSession, tenant_id: uuid.UUID, variant_id: uuid.UUID, *, for_update: bool = False
) -> ProductVariant | None:
    stmt = (
        select(ProductVariant)
        .where(ProductVariant.tenant_id == tenant_id, ProductVariant.id == variant_id)
        .options(selectinload(ProductVariant.product))
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update(of=ProductVariant)
    return await session.scalar(stmt)


async def take_stock(
    session: AsyncSession, tenant_id: uuid.UUID, variant_id: uuid.UUID, quantity: int
) -> int | None:
    """Takes ``quantity`` units if that many are in stock. Returns the stock left, or None
    when there weren't enough (nothing changes)."""
    return await session.scalar(
        update(ProductVariant)
        .where(
            ProductVariant.tenant_id == tenant_id,
            ProductVariant.id == variant_id,
            ProductVariant.stock >= quantity,
        )
        .values(stock=ProductVariant.stock - quantity)
        .returning(ProductVariant.stock)
    )


def add_audit(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor: User,
    action: str,
    request_id: uuid.UUID,
    details: dict[str, Any],
) -> None:
    session.add(
        AuditLog(
            tenant_id=tenant_id,
            actor_id=actor.id,
            actor_role=actor.role,
            action=action,
            action_request_id=request_id,
            details=details,
        )
    )


async def history(
    session: AsyncSession, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> list[tuple[AuditLog, str | None]]:
    rows = await session.execute(
        select(AuditLog, User.email)
        .outerjoin(User, (User.tenant_id == AuditLog.tenant_id) & (User.id == AuditLog.actor_id))
        .where(AuditLog.tenant_id == tenant_id, AuditLog.action_request_id == request_id)
        .order_by(AuditLog.created_at, AuditLog.id)
    )
    return [(log, email) for log, email in rows]


@dataclass(frozen=True)
class RequestRow:
    request: ActionRequest
    order: Order
    item: OrderItem
    variant: ProductVariant
    product: Product
    customer_email: str
    new_variant: ProductVariant | None
    decider: User | None


_NewVariant = aliased(ProductVariant)
_Decider = aliased(User)
_Customer = aliased(User)


def _rows_query() -> Select[Any]:
    return (
        select(
            ActionRequest,
            Order,
            OrderItem,
            ProductVariant,
            Product,
            _Customer.email,
            _NewVariant,
            _Decider,
        )
        .join(
            OrderItem,
            (OrderItem.tenant_id == ActionRequest.tenant_id)
            & (OrderItem.id == ActionRequest.order_item_id),
        )
        .join(Order, (Order.tenant_id == OrderItem.tenant_id) & (Order.id == OrderItem.order_id))
        .join(
            ProductVariant,
            (ProductVariant.tenant_id == OrderItem.tenant_id)
            & (ProductVariant.id == OrderItem.variant_id),
        )
        .join(
            Product,
            (Product.tenant_id == ProductVariant.tenant_id)
            & (Product.id == ProductVariant.product_id),
        )
        .join(
            _Customer,
            (_Customer.tenant_id == ActionRequest.tenant_id)
            & (_Customer.id == ActionRequest.requested_by),
        )
        .outerjoin(
            _NewVariant,
            (_NewVariant.tenant_id == ActionRequest.tenant_id)
            & (_NewVariant.id == ActionRequest.new_variant_id),
        )
        .outerjoin(
            _Decider,
            (_Decider.tenant_id == ActionRequest.tenant_id)
            & (_Decider.id == ActionRequest.decided_by),
        )
    )


def _to_row(row: Any) -> RequestRow:
    return RequestRow(*row)


async def row(
    session: AsyncSession, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> RequestRow | None:
    found = (
        await session.execute(
            _rows_query()
            .where(ActionRequest.tenant_id == tenant_id, ActionRequest.id == request_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    return _to_row(found) if found else None


async def page(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    status: ActionStatus,
    type_: ActionType | None,
    limit: int,
    offset: int,
) -> tuple[list[RequestRow], int]:
    conditions = [ActionRequest.tenant_id == tenant_id, ActionRequest.status == status.value]
    if type_ is not None:
        conditions.append(ActionRequest.type == type_.value)
    total = await session.scalar(select(func.count(ActionRequest.id)).where(*conditions)) or 0
    # Pending: oldest first, so nobody waits longest. Decided: most recent first.
    order: tuple[Any, ...] = (
        (ActionRequest.requested_at, ActionRequest.id)
        if status is ActionStatus.PENDING
        else (ActionRequest.decided_at.desc(), ActionRequest.id)
    )
    rows = await session.execute(
        _rows_query().where(*conditions).order_by(*order).limit(limit).offset(offset)
    )
    return [_to_row(r) for r in rows.all()], total
