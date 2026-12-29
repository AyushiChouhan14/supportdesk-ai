"""DEMO_MODE (no new accounts, capped uploads, nightly reset) and the per-IP API limit."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.documents_helpers import POLICY_MD, upload_storage
from tests.helpers import PASSWORD, access_token_for, make_tenant, make_user
from tests.test_documents_api import headers, tenant_with_staff, upload

from app.core.config import Settings, get_settings
from app.core.redis import get_redis
from app.core.roles import Role
from app.db.seed import TENANTS, SeedError, seed
from app.main import app
from app.models import Conversation, Document, Order, Tenant, User
from app.services.auth import DEMO_NO_NEW_ACCOUNTS
from app.services.demo import DemoResetRefusedError, reset_demo_data
from app.services.documents import DEMO_UPLOAD_LIMIT
from app.services.rate_limit import API_RATE_LIMITED

SEED_PASSWORD = "test-only-password"


@pytest.fixture()
def configure(client: httpx.AsyncClient) -> Iterator[Any]:
    """Changes the API's settings for this test."""
    overrides: dict[str, Any] = {}
    base = get_settings()

    def settings() -> Settings:
        return base.model_copy(update=overrides)

    app.dependency_overrides[get_settings] = settings
    yield overrides.update


def demo_settings(**overrides: Any) -> Settings:
    values = {
        "demo_mode": True,
        "seed_demo_password": SecretStr(SEED_PASSWORD),
        "app_env": "production",
        **overrides,
    }
    return get_settings().model_copy(update=values)


# --- Public config ------------------------------------------------------------------------


async def test_public_config_shares_no_logins_outside_demo_mode(client, configure) -> None:
    configure(seed_demo_password=SecretStr("not-for-the-public"))
    response = await client.get("/public-config")
    assert response.json() == {
        "demo_mode": False,
        "store_signup": True,
        "customer_signup": True,
        "demo_accounts": [],
        "demo_password": None,
    }
    assert "not-for-the-public" not in response.text


async def test_public_config_lists_the_shared_demo_logins(
    client, configure, db_session: AsyncSession
) -> None:
    configure(demo_mode=True, seed_demo_password=SecretStr(SEED_PASSWORD))
    body = (await client.get("/public-config")).json()
    assert body["demo_mode"] is True
    assert (body["store_signup"], body["customer_signup"]) == (False, False)
    assert body["demo_password"] == SEED_PASSWORD
    assert {
        "store_name": "Drapeo",
        "store_slug": "drapeo",
        "email": "customer@drapeo.demo",
        "role": "customer",
    } in body["demo_accounts"]
    assert {a["role"] for a in body["demo_accounts"]} == {"customer", "agent", "admin"}

    # Every listed login really is a seeded account.
    await seed(db_session, demo_settings(), storage=upload_storage())
    for account in body["demo_accounts"]:
        user = await db_session.scalar(
            select(User)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(Tenant.slug == account["store_slug"], User.email == account["email"])
        )
        assert user is not None and user.role == account["role"]


# --- No new accounts ----------------------------------------------------------------------


async def test_demo_mode_refuses_every_new_account(
    client: httpx.AsyncClient, configure, db_session: AsyncSession
) -> None:
    tenant = await tenant_with_staff(db_session, "demo-a")
    await db_session.commit()
    admin = await headers(client, "demo-a")
    configure(demo_mode=True, tenant_signup_enabled=True)

    attempts = [
        await client.post(
            "/auth/register-tenant",
            json={
                "tenant_name": "New Store",
                "tenant_slug": "new-store",
                "email": "owner@example.com",
                "password": PASSWORD,
            },
        ),
        await client.post(
            "/auth/register",
            json={"tenant_slug": "demo-a", "email": "new@example.com", "password": PASSWORD},
        ),
        await client.post(
            "/admin/agents",
            headers=admin,
            json={"email": "agent2@example.com", "password": PASSWORD},
        ),
    ]
    for response in attempts:
        assert response.status_code == 403, response.text
        assert response.json()["detail"] == DEMO_NO_NEW_ACCOUNTS
    assert await db_session.scalar(select(func.count()).select_from(Tenant)) == 1
    users = await db_session.scalar(
        select(func.count()).select_from(User).where(User.tenant_id == tenant.id)
    )
    assert users == 3
    # The seeded accounts still sign in.
    assert await access_token_for(client, "demo-a", "customer@demo-a.test")


async def test_without_demo_mode_an_admin_still_adds_agents(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await tenant_with_staff(db_session, "demo-b")
    await db_session.commit()
    created = await client.post(
        "/admin/agents",
        headers=await headers(client, "demo-b"),
        json={"email": "agent2@example.com", "password": PASSWORD},
    )
    assert created.status_code == 201


# --- Upload caps --------------------------------------------------------------------------


async def test_demo_mode_caps_a_stores_documents(
    client: httpx.AsyncClient, configure, db_session: AsyncSession
) -> None:
    await tenant_with_staff(db_session, "demo-c")
    await db_session.commit()
    admin = await headers(client, "demo-c")
    configure(demo_mode=True, demo_max_documents_per_store=1)

    assert (await upload(client, admin)).status_code == 201
    refused = await upload(client, admin, filename="other.md", data=POLICY_MD + b"\nMore.")
    assert refused.status_code == 422
    assert "already has 1 documents" in refused.json()["detail"]
    assert await db_session.scalar(select(func.count()).select_from(Document)) == 1


async def test_demo_mode_caps_uploads_per_store_per_day(
    client: httpx.AsyncClient, configure, db_session: AsyncSession
) -> None:
    await tenant_with_staff(db_session, "demo-d")
    await tenant_with_staff(db_session, "demo-e")
    await db_session.commit()
    configure(demo_mode=True, demo_uploads_per_store_per_day=1)
    admin_d = await headers(client, "demo-d")

    assert (await upload(client, admin_d)).status_code == 201
    refused = await upload(client, admin_d, filename="other.md", data=POLICY_MD + b"\nMore.")
    assert refused.status_code == 429
    assert refused.json()["detail"] == DEMO_UPLOAD_LIMIT
    assert 0 < int(refused.headers["retry-after"]) <= 24 * 60 * 60
    # Another store has its own count.
    assert (await upload(client, await headers(client, "demo-e"))).status_code == 201


async def test_demo_uploads_fail_closed_when_redis_is_down(
    client: httpx.AsyncClient, configure, db_session: AsyncSession
) -> None:
    await tenant_with_staff(db_session, "demo-f")
    await db_session.commit()
    admin = await headers(client, "demo-f")
    configure(demo_mode=True, api_requests_per_ip_per_minute=0)
    broken = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    app.dependency_overrides[get_redis] = lambda: broken
    try:
        response = await upload(client, admin)
    finally:
        await broken.aclose()
    assert response.status_code == 503
    assert await db_session.scalar(select(func.count()).select_from(Document)) == 0


# --- Seeding and the nightly reset ---------------------------------------------------------


async def test_production_seeds_only_in_demo_mode(db_session: AsyncSession) -> None:
    with pytest.raises(SeedError, match="production"):
        await seed(db_session, demo_settings(demo_mode=False))
    assert await seed(db_session, demo_settings(), storage=upload_storage()) is True


async def test_reset_refuses_without_demo_mode(db_session: AsyncSession) -> None:
    tenant = await make_tenant(db_session, "keep-me")
    await db_session.commit()
    with pytest.raises(DemoResetRefusedError):
        await reset_demo_data(db_session, demo_settings(demo_mode=False), upload_storage())
    assert await db_session.get(Tenant, tenant.id) is not None


async def test_reset_puts_the_demo_back_and_keeps_widget_keys(
    db_session: AsyncSession,
) -> None:
    storage = upload_storage()
    settings = demo_settings()
    await seed(db_session, settings, storage=storage)
    drapeo = await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
    assert drapeo is not None
    drapeo_id, widget_key = drapeo.id, drapeo.widget_key
    orders_before = await db_session.scalar(select(func.count()).select_from(Order))
    old_files = list(await db_session.scalars(select(Document.storage_key)))

    # What visitors do during the day.
    customer = await db_session.scalar(
        select(User).where(User.tenant_id == drapeo_id, User.email == "customer@drapeo.demo")
    )
    assert customer is not None
    db_session.add(Conversation(tenant_id=drapeo_id, customer_id=customer.id))
    drapeo.widget_allowed_origins = [*drapeo.widget_allowed_origins, "https://visitor.test"]
    intruder = await make_tenant(db_session, "visitor-store")
    await make_user(db_session, intruder, "x@visitor.test", Role.ADMIN)
    await db_session.commit()

    result = await reset_demo_data(db_session, settings, storage)

    assert result is not None
    assert result.stores_removed == 1 and result.files_removed == len(old_files)
    assert all(not storage.exists(key) for key in old_files)
    slugs = set(await db_session.scalars(select(Tenant.slug)))
    assert slugs == {spec.slug for spec in TENANTS}
    db_session.expire_all()
    drapeo = await db_session.get(Tenant, drapeo_id)
    assert drapeo is not None and drapeo.widget_key == widget_key
    assert "https://visitor.test" not in drapeo.widget_allowed_origins
    assert await db_session.scalar(select(func.count()).select_from(Conversation)) == 0
    assert await db_session.scalar(select(func.count()).select_from(Order)) == orders_before
    # The policies are back, in new files.
    new_files = list(await db_session.scalars(select(Document.storage_key)))
    assert len(new_files) == len(old_files) and all(storage.exists(k) for k in new_files)


# --- Per-IP API limit ---------------------------------------------------------------------


async def test_the_api_limits_requests_per_ip(client: httpx.AsyncClient, configure) -> None:
    configure(api_requests_per_ip_per_minute=3)
    codes = [(await client.get("/public-config")).status_code for _ in range(3)]
    refused = await client.get("/auth/me")
    assert codes == [200, 200, 200]
    assert refused.status_code == 429
    assert refused.json()["detail"] == API_RATE_LIMITED
    assert 0 < int(refused.headers["retry-after"]) <= 60
    # Probes are never limited.
    assert (await client.get("/health")).status_code == 200
    assert (await client.get("/ready")).status_code == 200


async def test_the_api_limit_is_per_client_behind_a_trusted_proxy(
    client: httpx.AsyncClient, configure
) -> None:
    configure(api_requests_per_ip_per_minute=2, trusted_proxy_ips="127.0.0.1")
    one = {"X-Forwarded-For": "198.51.100.7"}
    two = {"X-Forwarded-For": "198.51.100.8"}
    assert [(await client.get("/public-config", headers=one)).status_code for _ in range(3)] == [
        200,
        200,
        429,
    ]
    assert (await client.get("/public-config", headers=two)).status_code == 200


async def test_the_api_limit_fails_open_when_redis_is_down(
    client: httpx.AsyncClient, configure
) -> None:
    configure(api_requests_per_ip_per_minute=1)
    broken = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    app.dependency_overrides[get_redis] = lambda: broken
    try:
        codes = [(await client.get("/public-config")).status_code for _ in range(3)]
    finally:
        await broken.aclose()
    assert codes == [200, 200, 200]


async def test_zero_turns_the_api_limit_off(client: httpx.AsyncClient, configure) -> None:
    configure(api_requests_per_ip_per_minute=0)
    codes = {(await client.get("/public-config")).status_code for _ in range(20)}
    assert codes == {200}


def test_settings_reject_a_negative_limit() -> None:
    with pytest.raises(ValueError):
        Settings.model_validate(
            {**get_settings().model_dump(), "api_requests_per_ip_per_minute": -1}
        )
