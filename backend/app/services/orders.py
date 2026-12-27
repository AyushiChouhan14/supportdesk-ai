import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.core.order_status import FULFILMENT_STEPS, OrderStatus
from app.models import Order, OrderItem, User
from app.repositories import orders
from app.schemas.store import OrderDetail, OrderItemOut, OrderSummary, TimelineStep

# Same response for "does not exist", "another customer's" and "another tenant's",
# so the endpoint cannot be used to probe which order ids exist.
ORDER_NOT_FOUND = "Order not found"


def _step_times(order: Order) -> dict[OrderStatus, datetime | None]:
    return {
        OrderStatus.PLACED: order.placed_at,
        OrderStatus.PACKED: order.packed_at,
        OrderStatus.SHIPPED: order.shipped_at,
        OrderStatus.OUT_FOR_DELIVERY: order.out_for_delivery_at,
        OrderStatus.DELIVERED: order.delivered_at,
    }


def build_timeline(order: Order) -> list[TimelineStep]:
    """Fulfilment steps up to the current status are reached; later ones are upcoming.

    A cancelled order shows only the steps it actually reached, then the cancellation.
    """
    status = OrderStatus(order.status)
    times = _step_times(order)
    if status is OrderStatus.CANCELLED:
        reached = [
            TimelineStep(status=step, reached=True, at=times[step])
            for step in FULFILMENT_STEPS
            if step is OrderStatus.PLACED or times[step] is not None
        ]
        cancelled = TimelineStep(status=status, reached=True, at=order.cancelled_at)
        return [*reached, cancelled]

    current = FULFILMENT_STEPS.index(status)
    return [
        TimelineStep(
            status=step,
            reached=index <= current,
            at=times[step] if index <= current else None,
        )
        for index, step in enumerate(FULFILMENT_STEPS)
    ]


def _item_out(item: OrderItem) -> OrderItemOut:
    variant = item.variant
    product = variant.product
    return OrderItemOut(
        id=item.id,
        product_id=product.id,
        product_name=product.name,
        category=product.category,
        image_url=product.image_url,
        size=variant.size,
        colour=variant.colour,
        quantity=item.quantity,
        price_paise=item.price_paise,
        line_total_paise=item.price_paise * item.quantity,
    )


def _summary(order: Order) -> OrderSummary:
    first = order.items[0].variant.product if order.items else None
    return OrderSummary(
        id=order.id,
        order_number=order.order_number,
        status=OrderStatus(order.status),
        total_paise=order.total_paise,
        placed_at=order.placed_at,
        delivered_at=order.delivered_at,
        item_count=sum(item.quantity for item in order.items),
        preview_name=first.name if first else None,
        preview_image_url=first.image_url if first else None,
    )


async def list_my_orders(session: AsyncSession, customer: User) -> list[OrderSummary]:
    rows = await orders.list_for_customer(session, customer.tenant_id, customer.id)
    return [_summary(order) for order in rows]


async def get_my_order(session: AsyncSession, customer: User, order_id: uuid.UUID) -> OrderDetail:
    order = await orders.get_for_customer(session, customer.tenant_id, customer.id, order_id)
    if order is None:
        raise NotFoundError(ORDER_NOT_FOUND)
    return OrderDetail(
        id=order.id,
        order_number=order.order_number,
        status=OrderStatus(order.status),
        total_paise=order.total_paise,
        placed_at=order.placed_at,
        delivered_at=order.delivered_at,
        cancelled_at=order.cancelled_at,
        items=[_item_out(item) for item in order.items],
        timeline=build_timeline(order),
    )
