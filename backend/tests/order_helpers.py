import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.actions import ActionStatus, ActionType
from app.core.order_status import OrderStatus
from app.models import ActionRequest, Order, OrderItem, Product, ProductVariant, Tenant, User


async def make_product(
    session: AsyncSession,
    tenant: Tenant,
    name: str,
    category: str,
    stock_by_size: dict[str, int],
    *,
    price_paise: int = 149_900,
    colour: str = "Indigo",
) -> Product:
    product = Product(
        tenant_id=tenant.id,
        sku=f"SKU-{uuid.uuid4().hex[:10]}",
        name=name,
        category=category,
        price_paise=price_paise,
    )
    product.variants = [
        ProductVariant(tenant_id=tenant.id, size=size, colour=colour, stock=stock, position=i)
        for i, (size, stock) in enumerate(stock_by_size.items())
    ]
    session.add(product)
    await session.flush()
    return product


async def make_order(
    session: AsyncSession,
    customer: User,
    number: str,
    variants: Sequence[ProductVariant],
    *,
    status: OrderStatus = OrderStatus.DELIVERED,
    delivered_at: datetime | None = None,
    placed_at: datetime | None = None,
) -> Order:
    """An order whose step times are consistent with its status."""
    placed = placed_at or (delivered_at - timedelta(days=3) if delivered_at else None)
    assert placed is not None, "give placed_at or delivered_at"
    times: dict[str, datetime | None] = {"placed_at": placed}
    if status in (OrderStatus.SHIPPED, OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED):
        times |= {
            "packed_at": placed + timedelta(hours=8),
            "shipped_at": placed + timedelta(days=1),
        }
    if status in (OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED):
        times["out_for_delivery_at"] = placed + timedelta(days=2)
    if status is OrderStatus.DELIVERED:
        times["delivered_at"] = delivered_at
    if status is OrderStatus.CANCELLED:
        times["cancelled_at"] = placed + timedelta(hours=2)
    items = [
        OrderItem(
            tenant_id=customer.tenant_id,
            variant_id=variant.id,
            quantity=1,
            price_paise=149_900,
            position=position,
        )
        for position, variant in enumerate(variants)
    ]
    order = Order(
        tenant_id=customer.tenant_id,
        customer_id=customer.id,
        order_number=number,
        status=status.value,
        total_paise=149_900 * len(items),
        **times,
    )
    order.items = items
    session.add(order)
    await session.flush()
    return order


async def make_return_request(
    session: AsyncSession,
    order: Order,
    item_number: int,
    *,
    status: ActionStatus,
    requested_at: datetime,
    decided_at: datetime | None = None,
) -> ActionRequest:
    """A return request the customer already confirmed, as an agent left it."""
    item = order.items[item_number - 1]
    request = ActionRequest(
        tenant_id=order.tenant_id,
        order_item_id=item.id,
        requested_by=order.customer_id,
        type=ActionType.RETURN.value,
        status=status.value,
        quantity=item.quantity,
        refund_paise=item.price_paise * item.quantity,
        idempotency_key=uuid.uuid4().hex,
        requested_at=requested_at,
        decided_at=None if status is ActionStatus.PENDING else decided_at or requested_at,
        decision_note=None,
    )
    session.add(request)
    await session.flush()
    return request
