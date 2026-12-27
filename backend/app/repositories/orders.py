import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Order, OrderItem, ProductVariant

_ITEMS_WITH_PRODUCTS = (
    selectinload(Order.items).selectinload(OrderItem.variant).selectinload(ProductVariant.product)
)


async def list_for_customer(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID
) -> Sequence[Order]:
    result = await session.scalars(
        select(Order)
        .where(Order.tenant_id == tenant_id, Order.customer_id == customer_id)
        .order_by(Order.placed_at.desc(), Order.id)
        .options(_ITEMS_WITH_PRODUCTS)
    )
    return result.all()


async def get_for_customer(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID, order_id: uuid.UUID
) -> Order | None:
    return await session.scalar(
        select(Order)
        .where(
            Order.tenant_id == tenant_id,
            Order.customer_id == customer_id,
            Order.id == order_id,
        )
        .options(_ITEMS_WITH_PRODUCTS)
    )
