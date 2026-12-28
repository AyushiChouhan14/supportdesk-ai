"""One order item's return or exchange decision, read from the database.

Shared by the chat tool that proposes a request and by the customer's Confirm, so both
apply the same rules. Approval re-decides with locked rows (see app.services.actions).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.actions import ActionType
from app.core.order_status import OrderStatus
from app.core.returns import Eligibility, check_eligibility
from app.models import Order, OrderItem, ProductVariant
from app.repositories import orders


@dataclass(frozen=True)
class ItemDecision:
    eligibility: Eligibility
    # Exchanges: the variant the customer would get, when the product has that size.
    new_variant: ProductVariant | None = None
    in_stock_sizes: list[str] | None = None


def find_size(variants: Sequence[ProductVariant], size: str | None) -> ProductVariant | None:
    """The variant with this size, ignoring case and spaces ("m" finds "M")."""
    if size is None:
        return None
    wanted = size.strip().casefold()
    return next((v for v in variants if v.size.strip().casefold() == wanted), None)


async def decide_item(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    order: Order,
    item: OrderItem,
    *,
    kind: ActionType,
    new_size: str | None,
    now: datetime,
) -> ItemDecision:
    variant = item.variant
    stock_by_size: dict[str, int] | None = None
    target: ProductVariant | None = None
    if kind is ActionType.EXCHANGE:
        siblings = [
            v
            for v in await orders.variants_of_product(session, tenant_id, variant.product_id)
            if v.colour == variant.colour
        ]
        stock_by_size = {v.size: v.stock for v in siblings}
        target = find_size(siblings, new_size)
    decision = check_eligibility(
        kind=kind.value,
        order_status=OrderStatus(order.status),
        delivered_at=order.delivered_at,
        category=variant.product.category,
        now=now,
        current_size=variant.size,
        new_size=target.size if target else new_size,
        stock_by_size=stock_by_size,
        quantity=item.quantity,
    )
    in_stock = (
        [size for size, stock in stock_by_size.items() if stock >= item.quantity]
        if stock_by_size is not None
        else None
    )
    return ItemDecision(decision, target, in_stock)
