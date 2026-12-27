import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.models import (
    Document,
    Order,
    OrderItem,
    Product,
    ProductVariant,
    Tenant,
    User,
)

RETURN_POLICY = """Returns allowed within 14 days of delivery.
Innerwear is not returnable.
Exchange needs the new size in stock.
Every refund needs agent approval.
"""


class SeedError(RuntimeError):
    pass


async def seed(session: AsyncSession, settings: Settings) -> bool:
    """Create the Drapeo demo tenant. Returns False if it already exists."""
    if settings.app_env == "production":
        raise SeedError("Refusing to seed demo data when APP_ENV=production")
    if settings.seed_demo_password is None or not settings.seed_demo_password.get_secret_value():
        raise SeedError("SEED_DEMO_PASSWORD must be set to seed demo users")

    existing = await session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
    if existing is not None:
        return False

    tenant = Tenant(name="Drapeo", slug="drapeo", widget_key=secrets.token_urlsafe(24))
    session.add(tenant)
    await session.flush()

    password_hash = hash_password(settings.seed_demo_password.get_secret_value())
    customer = User(
        tenant_id=tenant.id,
        email="customer@drapeo.demo",
        password_hash=password_hash,
        role="customer",
    )
    session.add_all(
        [
            User(
                tenant_id=tenant.id,
                email="admin@drapeo.demo",
                password_hash=password_hash,
                role="admin",
            ),
            User(
                tenant_id=tenant.id,
                email="agent@drapeo.demo",
                password_hash=password_hash,
                role="agent",
            ),
            customer,
        ]
    )
    await session.flush()

    kurta = Product(
        tenant_id=tenant.id, name="Cotton Kurta", category="apparel", price_paise=149900
    )
    innerwear = Product(
        tenant_id=tenant.id, name="Everyday Innerwear", category="innerwear", price_paise=49900
    )
    session.add_all([kurta, innerwear])
    await session.flush()

    kurta_m = ProductVariant(
        tenant_id=tenant.id, product_id=kurta.id, size="M", colour="indigo", stock=8
    )
    session.add_all(
        [
            kurta_m,
            ProductVariant(
                tenant_id=tenant.id, product_id=kurta.id, size="L", colour="indigo", stock=0
            ),
            ProductVariant(
                tenant_id=tenant.id, product_id=innerwear.id, size="M", colour="black", stock=12
            ),
        ]
    )
    await session.flush()

    order = Order(
        tenant_id=tenant.id,
        customer_id=customer.id,
        status="delivered",
        total_paise=149900,
        delivered_at=datetime.now(UTC) - timedelta(days=5),
    )
    session.add(order)
    await session.flush()
    session.add_all(
        [
            OrderItem(
                tenant_id=tenant.id,
                order_id=order.id,
                variant_id=kurta_m.id,
                quantity=1,
                price_paise=149900,
            ),
            Document(
                tenant_id=tenant.id,
                title="Return policy",
                status="pending",
                content_hash=hashlib.sha256(RETURN_POLICY.encode()).hexdigest(),
            ),
        ]
    )
    await session.commit()
    return True


async def main() -> None:
    from app.db.session import SessionLocal, engine

    try:
        async with SessionLocal() as session:
            created = await seed(session, get_settings())
    finally:
        await engine.dispose()
    if created:
        print("Seeded Drapeo tenant, users, catalog, order, and return policy document")
    else:
        print("Seed skipped: Drapeo tenant already exists")


if __name__ == "__main__":
    asyncio.run(main())
