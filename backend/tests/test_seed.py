from datetime import timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.security import verify_password
from app.db.seed import SeedError, seed
from app.models import Order, Tenant, User

TEST_PASSWORD = "test-only-password"


def seed_settings(**overrides):
    values = {"seed_demo_password": SecretStr(TEST_PASSWORD), "app_env": "test", **overrides}
    return get_settings().model_copy(update=values)


async def test_seed_creates_drapeo_tenant_with_scoped_data(db_session) -> None:
    assert await seed(db_session, seed_settings()) is True

    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
    assert tenant is not None
    assert len(tenant.widget_key) >= 24

    users = (await db_session.scalars(select(User).where(User.tenant_id == tenant.id))).all()
    assert sorted(user.role for user in users) == ["admin", "agent", "customer"]
    assert all(verify_password(TEST_PASSWORD, user.password_hash) for user in users)

    order = await db_session.scalar(select(Order).where(Order.tenant_id == tenant.id))
    assert order is not None
    assert isinstance(order.total_paise, int)
    assert order.delivered_at is not None
    assert order.delivered_at.utcoffset() == timedelta(0)


async def test_seed_is_idempotent(db_session) -> None:
    assert await seed(db_session, seed_settings()) is True
    assert await seed(db_session, seed_settings()) is False
    count = await db_session.scalar(
        select(func.count()).select_from(Tenant).where(Tenant.slug == "drapeo")
    )
    assert count == 1


async def test_seed_refuses_production(db_session) -> None:
    with pytest.raises(SeedError, match="production"):
        await seed(db_session, seed_settings(app_env="production"))
    assert await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo")) is None


async def test_seed_requires_password_from_environment(db_session) -> None:
    with pytest.raises(SeedError, match="SEED_DEMO_PASSWORD"):
        await seed(db_session, seed_settings(seed_demo_password=None))
    assert await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo")) is None
