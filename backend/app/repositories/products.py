import uuid
from collections.abc import Sequence

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Product, ProductVariant


def _in_stock(tenant_id: uuid.UUID):
    return (
        exists()
        .where(
            ProductVariant.tenant_id == tenant_id,
            ProductVariant.product_id == Product.id,
            ProductVariant.stock > 0,
        )
        .correlate(Product)
    )


async def list_page(
    session: AsyncSession, tenant_id: uuid.UUID, *, limit: int, offset: int
) -> tuple[Sequence[tuple[Product, bool]], int]:
    total = await session.scalar(
        select(func.count()).select_from(Product).where(Product.tenant_id == tenant_id)
    )
    rows = await session.execute(
        select(Product, _in_stock(tenant_id).label("in_stock"))
        .where(Product.tenant_id == tenant_id)
        .order_by(Product.name, Product.id)
        .limit(limit)
        .offset(offset)
    )
    return [(product, bool(in_stock)) for product, in_stock in rows.all()], total or 0


async def get_with_variants(
    session: AsyncSession, tenant_id: uuid.UUID, product_id: uuid.UUID
) -> Product | None:
    return await session.scalar(
        select(Product)
        .where(Product.tenant_id == tenant_id, Product.id == product_id)
        .options(selectinload(Product.variants))
    )
