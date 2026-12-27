import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.models import Product, User
from app.repositories import products
from app.schemas.store import ProductDetail, ProductPage, ProductSummary, VariantOut

PRODUCT_NOT_FOUND = "Product not found"


def _summary(product: Product, in_stock: bool) -> ProductSummary:
    return ProductSummary(
        id=product.id,
        sku=product.sku,
        name=product.name,
        category=product.category,
        price_paise=product.price_paise,
        image_url=product.image_url,
        in_stock=in_stock,
    )


async def list_products(
    session: AsyncSession, user: User, *, limit: int, offset: int
) -> ProductPage:
    rows, total = await products.list_page(session, user.tenant_id, limit=limit, offset=offset)
    return ProductPage(
        items=[_summary(product, in_stock) for product, in_stock in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


async def get_product(session: AsyncSession, user: User, product_id: uuid.UUID) -> ProductDetail:
    product = await products.get_with_variants(session, user.tenant_id, product_id)
    if product is None:
        raise NotFoundError(PRODUCT_NOT_FOUND)
    in_stock = any(variant.stock > 0 for variant in product.variants)
    return ProductDetail(
        **_summary(product, in_stock).model_dump(),
        description=product.description,
        variants=[
            VariantOut(id=v.id, size=v.size, colour=v.colour, stock=v.stock)
            for v in product.variants
        ],
    )
