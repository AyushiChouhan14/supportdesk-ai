import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.helpers import (
    PASSWORD,
    access_token_for,
    bearer,
    login,
    make_tenant,
    make_user,
    refresh_cookie_value,
    refresh_set_cookie,
    with_refresh_cookie,
)

from app.core.config import get_settings
from app.core.redis import get_redis
from app.core.roles import Role
from app.core.security import create_access_token, hash_refresh_token, new_refresh_token
from app.db.session import SessionLocal
from app.main import app
from app.models import RefreshToken, Tenant, User
from app.repositories import refresh_tokens

INVALID_CREDENTIALS = {"detail": "Invalid tenant, email or password"}


@pytest.fixture()
async def store(db_session: AsyncSession):
    tenant = await make_tenant(db_session, "store-a")
    await make_user(db_session, tenant, "shopper@example.com", Role.CUSTOMER)
    return tenant


# --- registration ---------------------------------------------------------------------------


async def test_register_creates_customer_and_sets_secure_refresh_cookie(
    client: httpx.AsyncClient, store, db_session: AsyncSession
) -> None:
    response = await client.post(
        "/auth/register",
        json={"tenant_slug": "store-a", "email": "New@Example.com", "password": PASSWORD},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["user"]["role"] == "customer"
    assert body["user"]["email"] == "new@example.com"
    assert body["user"]["tenant"]["slug"] == "store-a"
    assert body["expires_in"] == get_settings().access_token_ttl_seconds

    cookie = refresh_set_cookie(response)
    assert cookie is not None
    attributes = cookie.lower()
    assert "httponly" in attributes
    assert "samesite=strict" in attributes
    assert f"path={get_settings().refresh_cookie_path}" in attributes
    assert ("secure" in attributes) is get_settings().refresh_cookie_secure
    assert response.headers["cache-control"] == "no-store"

    stored = await db_session.scalar(select(User).where(User.email == "new@example.com"))
    assert stored is not None and stored.password_hash.startswith("$argon2id$")


@pytest.mark.parametrize(
    "extra",
    [{"role": "admin"}, {"role": "agent"}, {"tenant_id": "00000000-0000-0000-0000-000000000000"}],
)
async def test_register_rejects_role_or_tenant_in_body(
    client: httpx.AsyncClient, store, extra: dict[str, str]
) -> None:
    response = await client.post(
        "/auth/register",
        json={"tenant_slug": "store-a", "email": "sneaky@example.com", "password": PASSWORD}
        | extra,
    )
    assert response.status_code == 422


async def test_register_rejects_duplicate_email_in_same_tenant(
    client: httpx.AsyncClient, store
) -> None:
    response = await client.post(
        "/auth/register",
        json={"tenant_slug": "store-a", "email": "SHOPPER@example.com", "password": PASSWORD},
    )
    assert response.status_code == 409


async def test_same_email_can_register_in_different_tenants(
    client: httpx.AsyncClient, store, db_session: AsyncSession
) -> None:
    await make_tenant(db_session, "store-b")
    response = await client.post(
        "/auth/register",
        json={"tenant_slug": "store-b", "email": "shopper@example.com", "password": PASSWORD},
    )
    assert response.status_code == 201


async def test_register_unknown_tenant_is_404(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/auth/register",
        json={"tenant_slug": "nope", "email": "a@example.com", "password": PASSWORD},
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/auth/login", {"tenant_slug": "store-a\x00", "email": "a@example.com", "password": "x"}),
        ("/auth/login", {"tenant_slug": "store-a", "email": "a\x00@example.com", "password": "x"}),
        (
            "/auth/register-tenant",
            {
                "tenant_name": "Bad\x00 Store",
                "tenant_slug": "bad-store",
                "email": "owner@bad.test",
                "password": PASSWORD,
            },
        ),
    ],
)
async def test_nul_bytes_in_auth_fields_are_refused_not_a_crash(
    client: httpx.AsyncClient, store, path: str, body: dict
) -> None:
    response = await client.post(path, json=body)
    assert response.status_code == 422


async def test_register_rejects_short_password(client: httpx.AsyncClient, store) -> None:
    response = await client.post(
        "/auth/register",
        json={"tenant_slug": "store-a", "email": "a@example.com", "password": "short"},
    )
    assert response.status_code == 422


async def test_register_tenant_creates_admin(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/auth/register-tenant",
        json={
            "tenant_name": "Store C",
            "tenant_slug": "store-c",
            "email": "owner@example.com",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["user"]["role"] == "admin"

    duplicate = await client.post(
        "/auth/register-tenant",
        json={
            "tenant_name": "Other",
            "tenant_slug": "store-c",
            "email": "x@example.com",
            "password": PASSWORD,
        },
    )
    assert duplicate.status_code == 409


async def test_register_tenant_can_be_disabled(client: httpx.AsyncClient) -> None:
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"tenant_signup_enabled": False}
    )
    response = await client.post(
        "/auth/register-tenant",
        json={
            "tenant_name": "Store D",
            "tenant_slug": "store-d",
            "email": "owner@example.com",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 403


# --- login ----------------------------------------------------------------------------------


async def test_login_succeeds_with_tenant_slug(client: httpx.AsyncClient, store) -> None:
    response = await login(client, "store-a", "Shopper@Example.com")
    assert response.status_code == 200
    assert response.json()["user"]["email"] == "shopper@example.com"
    assert refresh_set_cookie(response) is not None


async def test_wrong_password_is_rejected(client: httpx.AsyncClient, store) -> None:
    response = await login(client, "store-a", "shopper@example.com", "wrong-password-123")
    assert response.status_code == 401
    assert response.json() == INVALID_CREDENTIALS
    assert refresh_set_cookie(response) is None


async def test_unknown_email_and_unknown_tenant_look_like_wrong_password(
    client: httpx.AsyncClient, store
) -> None:
    unknown_email = await login(client, "store-a", "ghost@example.com")
    unknown_tenant = await login(client, "no-such-store", "shopper@example.com")
    assert unknown_email.status_code == unknown_tenant.status_code == 401
    assert unknown_email.json() == unknown_tenant.json() == INVALID_CREDENTIALS


async def test_repeated_failures_lock_the_account(client: httpx.AsyncClient, store) -> None:
    for _ in range(get_settings().login_max_failures):
        failed = await login(client, "store-a", "shopper@example.com", "wrong-pass-1")
        assert failed.status_code == 401

    blocked = await login(client, "store-a", "shopper@example.com")
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


async def test_successful_login_resets_failure_count(client: httpx.AsyncClient, store) -> None:
    max_failures = get_settings().login_max_failures
    for _ in range(max_failures - 1):
        await login(client, "store-a", "shopper@example.com", "wrong-pass-1")
    assert (await login(client, "store-a", "shopper@example.com")).status_code == 200
    for _ in range(max_failures - 1):
        await login(client, "store-a", "shopper@example.com", "wrong-pass-1")
    assert (await login(client, "store-a", "shopper@example.com")).status_code == 200


async def test_concurrent_failures_cannot_exceed_the_account_limit(
    redis_client: Redis,
) -> None:
    slug = f"lock-{uuid.uuid4().hex[:10]}"
    email = "shopper@example.com"
    async with SessionLocal() as session:
        tenant = await make_tenant(session, slug)
        await make_user(session, tenant, email, Role.CUSTOMER)
        await session.commit()
        tenant_id = tenant.id

    app.dependency_overrides[get_redis] = lambda: redis_client
    transport = httpx.ASGITransport(app=app)
    attempts = get_settings().login_max_failures + 10
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as concurrent:
            responses = await asyncio.gather(
                *[login(concurrent, slug, email, "wrong-pass-1") for _ in range(attempts)]
            )
        statuses = [response.status_code for response in responses]
        assert statuses.count(401) == get_settings().login_max_failures
        assert statuses.count(429) == 10
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as concurrent:
            blocked = await login(concurrent, slug, email)
            assert blocked.status_code == 429
            still_ok = await login(concurrent, slug, "other@example.com")
            assert still_ok.status_code == 401
    finally:
        app.dependency_overrides.clear()
        async with SessionLocal() as session:
            await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
            await session.commit()


async def test_too_many_attempts_from_one_ip_are_blocked(client: httpx.AsyncClient, store) -> None:
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"login_ip_max_attempts": 3}
    )
    for index in range(3):
        await login(client, "store-a", f"user{index}@example.com")
    blocked = await login(client, "store-a", "shopper@example.com")
    assert blocked.status_code == 429


async def test_login_fails_closed_when_redis_is_down(client: httpx.AsyncClient, store) -> None:
    unreachable = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    app.dependency_overrides[get_redis] = lambda: unreachable
    try:
        response = await login(client, "store-a", "shopper@example.com")
    finally:
        await unreachable.aclose()
    assert response.status_code == 503


# --- access tokens --------------------------------------------------------------------------


async def test_me_returns_current_user(client: httpx.AsyncClient, store) -> None:
    token = await access_token_for(client, "store-a", "shopper@example.com")
    response = await client.get("/auth/me", headers=bearer(token))
    assert response.status_code == 200
    assert response.json()["email"] == "shopper@example.com"
    assert response.json()["tenant"]["slug"] == "store-a"


async def test_me_requires_a_token(client: httpx.AsyncClient) -> None:
    response = await client.get("/auth/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_expired_access_token_is_rejected(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    tenant = await make_tenant(db_session, "store-e")
    user = await make_user(db_session, tenant, "late@example.com", Role.CUSTOMER)
    expired = create_access_token(
        user_id=user.id,
        tenant_id=tenant.id,
        role=user.role,
        now=datetime.now(UTC) - timedelta(hours=1),
    )
    response = await client.get("/auth/me", headers=bearer(expired))
    assert response.status_code == 401
    assert response.json() == {"detail": "Access token expired"}


async def test_refresh_token_cannot_be_used_as_access_token(
    client: httpx.AsyncClient, store
) -> None:
    response = await login(client, "store-a", "shopper@example.com")
    refresh = refresh_cookie_value(response)
    assert (await client.get("/auth/me", headers=bearer(refresh))).status_code == 401


async def test_token_for_deleted_user_is_rejected(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    tenant = await make_tenant(db_session, "store-f")
    user = await make_user(db_session, tenant, "gone@example.com", Role.CUSTOMER)
    token = create_access_token(user_id=user.id, tenant_id=tenant.id, role=user.role)
    await db_session.delete(user)
    await db_session.flush()
    assert (await client.get("/auth/me", headers=bearer(token))).status_code == 401


# --- refresh and logout ---------------------------------------------------------------------


async def test_refresh_rotates_the_token(client: httpx.AsyncClient, store) -> None:
    first = refresh_cookie_value(await login(client, "store-a", "shopper@example.com"))
    response = await client.post("/auth/refresh", headers=with_refresh_cookie(first))
    assert response.status_code == 200
    second = refresh_cookie_value(response)
    assert second != first
    me = await client.get("/auth/me", headers=bearer(response.json()["access_token"]))
    assert me.status_code == 200


async def test_reusing_a_rotated_refresh_token_ends_the_session(
    client: httpx.AsyncClient, store
) -> None:
    first = refresh_cookie_value(await login(client, "store-a", "shopper@example.com"))
    second = refresh_cookie_value(
        await client.post("/auth/refresh", headers=with_refresh_cookie(first))
    )

    reuse = await client.post("/auth/refresh", headers=with_refresh_cookie(first))
    assert reuse.status_code == 401
    cleared = refresh_set_cookie(reuse)
    assert cleared is not None and "max-age=0" in cleared.lower()

    # The legitimate latest token is revoked too, because the family was compromised.
    after = await client.post("/auth/refresh", headers=with_refresh_cookie(second))
    assert after.status_code == 401


async def test_expired_refresh_token_is_rejected(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    tenant = await make_tenant(db_session, "store-g")
    user = await make_user(db_session, tenant, "old@example.com", Role.CUSTOMER)
    raw = new_refresh_token(tenant.id)
    await refresh_tokens.create(
        db_session,
        tenant_id=tenant.id,
        user_id=user.id,
        token_hash=hash_refresh_token(raw),
        family_id=uuid.uuid4(),
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    response = await client.post("/auth/refresh", headers=with_refresh_cookie(raw))
    assert response.status_code == 401


@pytest.mark.parametrize("cookie", [None, "garbage", f"not-a-uuid.{'x' * 40}"])
async def test_refresh_without_valid_cookie_is_rejected(
    client: httpx.AsyncClient, cookie: str | None
) -> None:
    headers = with_refresh_cookie(cookie) if cookie else {}
    response = await client.post("/auth/refresh", headers=headers)
    assert response.status_code == 401


async def test_logout_revokes_the_refresh_token(
    client: httpx.AsyncClient, store, db_session: AsyncSession
) -> None:
    token = refresh_cookie_value(await login(client, "store-a", "shopper@example.com"))
    response = await client.post("/auth/logout", headers=with_refresh_cookie(token))
    assert response.status_code == 204
    cleared = refresh_set_cookie(response)
    assert cleared is not None and "max-age=0" in cleared.lower()

    stored = await db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(token))
    )
    assert stored is not None and stored.revoked_at is not None
    assert (
        await client.post("/auth/refresh", headers=with_refresh_cookie(token))
    ).status_code == 401


async def test_logout_without_cookie_is_harmless(client: httpx.AsyncClient) -> None:
    assert (await client.post("/auth/logout")).status_code == 204
