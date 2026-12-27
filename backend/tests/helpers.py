import secrets

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.roles import Role
from app.core.security import hash_password
from app.models import Tenant, User
from app.repositories import tenants, users

PASSWORD = "correct-horse-battery-staple"


async def make_tenant(session: AsyncSession, slug: str) -> Tenant:
    return await tenants.create(
        session, name=slug.title(), slug=slug, widget_key=secrets.token_urlsafe(24)
    )


async def make_user(
    session: AsyncSession, tenant: Tenant, email: str, role: Role, password: str = PASSWORD
) -> User:
    return await users.create(
        session,
        tenant_id=tenant.id,
        email=email,
        password_hash=hash_password(password),
        role=role,
    )


async def login(
    client: httpx.AsyncClient, slug: str, email: str, password: str = PASSWORD
) -> httpx.Response:
    return await client.post(
        "/auth/login", json={"tenant_slug": slug, "email": email, "password": password}
    )


async def access_token_for(client: httpx.AsyncClient, slug: str, email: str) -> str:
    response = await login(client, slug, email)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def refresh_set_cookie(response: httpx.Response) -> str | None:
    name = get_settings().refresh_cookie_name
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{name}="):
            return header
    return None


def refresh_cookie_value(response: httpx.Response) -> str:
    header = refresh_set_cookie(response)
    assert header is not None, "response did not set the refresh cookie"
    return header.split(";", 1)[0].split("=", 1)[1].strip('"')


def with_refresh_cookie(value: str) -> dict[str, str]:
    return {"Cookie": f"{get_settings().refresh_cookie_name}={value}"}
