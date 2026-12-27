from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.order_status import OrderStatus
from app.core.security import verify_password
from app.db.seed import SeedError, seed
from app.models import Order, OrderItem, Product, ProductVariant, Tenant, User

TEST_PASSWORD = "test-only-password"
DEMO_SLUGS = ("drapeo", "saanjh")


def seed_settings(**overrides):
    values = {"seed_demo_password": SecretStr(TEST_PASSWORD), "app_env": "test", **overrides}
    return get_settings().model_copy(update=values)


async def _count(session, model, tenant_id) -> int:
    return await session.scalar(
        select(func.count()).select_from(model).where(model.tenant_id == tenant_id)
    )


async def test_seed_creates_drapeo_tenant_with_scoped_data(db_session) -> None:
    assert await seed(db_session, seed_settings()) is True

    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
    assert tenant is not None
    assert len(tenant.widget_key) >= 24

    users = (await db_session.scalars(select(User).where(User.tenant_id == tenant.id))).all()
    assert sorted(user.role for user in users) == [
        "admin",
        "agent",
        "customer",
        "customer",
        "customer",
    ]
    assert "customer@drapeo.demo" in {user.email for user in users}
    assert all(verify_password(TEST_PASSWORD, user.password_hash) for user in users)

    order = await db_session.scalar(
        select(Order).where(Order.tenant_id == tenant.id, Order.delivered_at.is_not(None))
    )
    assert order is not None
    assert isinstance(order.total_paise, int)
    assert order.delivered_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize("slug", DEMO_SLUGS)
async def test_seed_creates_two_tenants_with_full_catalog_and_orders(db_session, slug) -> None:
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == slug))
    assert tenant is not None

    assert await _count(db_session, Product, tenant.id) == 30
    assert await _count(db_session, Order, tenant.id) == 20
    customers = await db_session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.tenant_id == tenant.id, User.role == "customer")
    )
    assert customers == 3

    statuses = Counter(
        await db_session.scalars(select(Order.status).where(Order.tenant_id == tenant.id))
    )
    assert set(statuses) == {status.value for status in OrderStatus}

    in_stock = await db_session.scalars(
        select(ProductVariant.stock).where(ProductVariant.tenant_id == tenant.id)
    )
    stocks = list(in_stock)
    assert any(stock == 0 for stock in stocks) and any(stock > 0 for stock in stocks)


@pytest.mark.parametrize("slug", DEMO_SLUGS)
async def test_seed_orders_delivered_5_and_30_days_ago(db_session, slug) -> None:
    before = datetime.now(UTC)
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == slug))
    delivered = await db_session.scalars(
        select(Order.delivered_at).where(
            Order.tenant_id == tenant.id, Order.status == OrderStatus.DELIVERED.value
        )
    )
    ages = {round((before - at).total_seconds() / 86400) for at in delivered}
    assert {5, 30} <= ages


async def test_seed_orders_are_internally_consistent(db_session) -> None:
    await seed(db_session, seed_settings())
    orders = (
        await db_session.scalars(
            select(Order).options(selectinload(Order.items).selectinload(OrderItem.variant))
        )
    ).all()
    assert len(orders) >= 40
    customers = {
        user.id: user
        for user in await db_session.scalars(select(User).where(User.role == "customer"))
    }
    for order in orders:
        assert order.items, order.order_number
        assert order.total_paise == sum(i.price_paise * i.quantity for i in order.items)
        assert order.customer_id in customers
        assert customers[order.customer_id].tenant_id == order.tenant_id
        for item in order.items:
            assert item.tenant_id == order.tenant_id
            assert item.variant.tenant_id == order.tenant_id
        if order.status == OrderStatus.CANCELLED.value:
            assert order.cancelled_at is not None and order.delivered_at is None
        if order.delivered_at is not None:
            assert order.placed_at < order.shipped_at < order.delivered_at


async def test_seed_is_idempotent(db_session) -> None:
    assert await seed(db_session, seed_settings()) is True

    async def snapshot() -> dict[str, int]:
        return {
            model.__tablename__: await db_session.scalar(select(func.count()).select_from(model))
            for model in (Tenant, User, Product, ProductVariant, Order, OrderItem)
        }

    first = await snapshot()
    assert await seed(db_session, seed_settings()) is False
    assert await snapshot() == first
    count = await db_session.scalar(
        select(func.count()).select_from(Tenant).where(Tenant.slug == "drapeo")
    )
    assert count == 1


async def test_seed_completes_a_partially_seeded_tenant(db_session) -> None:
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == "saanjh"))
    newest = await db_session.scalar(
        select(Order).where(Order.tenant_id == tenant.id).order_by(Order.order_number.desc())
    )
    await db_session.delete(newest)
    await db_session.flush()

    assert await seed(db_session, seed_settings()) is True
    assert await _count(db_session, Order, tenant.id) == 20


async def test_seed_refuses_production(db_session) -> None:
    with pytest.raises(SeedError, match="production"):
        await seed(db_session, seed_settings(app_env="production"))
    assert await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo")) is None


async def test_seed_requires_password_from_environment(db_session) -> None:
    with pytest.raises(SeedError, match="SEED_DEMO_PASSWORD"):
        await seed(db_session, seed_settings(seed_demo_password=None))
    assert await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo")) is None
