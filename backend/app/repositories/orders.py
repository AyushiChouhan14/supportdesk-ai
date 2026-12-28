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
    session: AsyncSession,
    tenant_id: uuid.UUID,
    customer_id: uuid.UUID,
    *,
    limit: int | None = None,
) -> Sequence[Order]:
    result = await session.scalars(
        select(Order)
        .where(Order.tenant_id == tenant_id, Order.customer_id == customer_id)
        .order_by(Order.placed_at.desc(), Order.id)
        .limit(limit)
        .options(_ITEMS_WITH_PRODUCTS)
    )
    return result.all()


async def get_by_number_for_customer(
    session: AsyncSession, tenant_id: uuid.UUID, customer_id: uuid.UUID, order_number: str
) -> Order | None:
    return await session.scalar(
        select(Order)
        .where(
            Order.tenant_id == tenant_id,
            Order.customer_id == customer_id,
            Order.order_number == order_number,
        )
        .options(_ITEMS_WITH_PRODUCTS)
    )


async def variants_of_product(
    session: AsyncSession, tenant_id: uuid.UUID, product_id: uuid.UUID
) -> Sequence[ProductVariant]:
    result = await session.scalars(
        select(ProductVariant)
        .where(ProductVariant.tenant_id == tenant_id, ProductVariant.product_id == product_id)
        .order_by(ProductVariant.position, ProductVariant.id)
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
