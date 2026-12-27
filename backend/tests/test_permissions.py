import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from tests.helpers import (
    PASSWORD,
    access_token_for,
    bearer,
    login,
    make_tenant,
    make_user,
    refresh_cookie_value,
    with_refresh_cookie,
)

from app.api.deps import AdminUser, AgentUser, CustomerUser
from app.core.errors import ServiceError
from app.core.roles import Role
from app.core.security import create_access_token
from app.db.session import get_db
from app.main import service_error_handler
from app.models import Tenant, User
from app.repositories import refresh_tokens


@dataclass
class TwoTenants:
    a: Tenant
    b: Tenant
    a_admin: User
    a_agent: User
    a_customer: User
    b_admin: User
    b_agent: User


@pytest.fixture()
async def tenants(db_session: AsyncSession) -> TwoTenants:
    a = await make_tenant(db_session, "alpha")
    b = await make_tenant(db_session, "beta")
    return TwoTenants(
        a=a,
        b=b,
        a_admin=await make_user(db_session, a, "admin@alpha.example.com", Role.ADMIN),
        a_agent=await make_user(db_session, a, "agent@alpha.example.com", Role.AGENT),
        a_customer=await make_user(db_session, a, "customer@alpha.example.com", Role.CUSTOMER),
        b_admin=await make_user(db_session, b, "admin@beta.example.com", Role.ADMIN),
        b_agent=await make_user(db_session, b, "agent@beta.example.com", Role.AGENT),
    )


# --- role dependencies ----------------------------------------------------------------------


@pytest.fixture()
async def role_client(db_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    probe = FastAPI()
    probe.add_exception_handler(ServiceError, service_error_handler)

    @probe.get("/customer")
    async def customer_only(user: CustomerUser) -> dict[str, str]:
        return {"role": user.role}

    @probe.get("/agent")
    async def agent_area(user: AgentUser) -> dict[str, str]:
        return {"role": user.role}

    @probe.get("/admin")
    async def admin_only(user: AdminUser) -> dict[str, str]:
        return {"role": user.role}

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    probe.dependency_overrides[get_db] = override_get_db
    transport = httpx.ASGITransport(app=probe)
    async with httpx.AsyncClient(transport=transport, base_url="http://probe") as client:
        yield client


@pytest.mark.parametrize(
    ("role", "path", "expected"),
    [
        (Role.CUSTOMER, "/customer", 200),
        (Role.CUSTOMER, "/agent", 403),
        (Role.CUSTOMER, "/admin", 403),
        (Role.AGENT, "/customer", 403),
        (Role.AGENT, "/agent", 200),
        (Role.AGENT, "/admin", 403),
        (Role.ADMIN, "/customer", 403),
        (Role.ADMIN, "/agent", 200),
        (Role.ADMIN, "/admin", 200),
    ],
)
async def test_role_dependency_matrix(
    role_client: httpx.AsyncClient, tenants: TwoTenants, role: Role, path: str, expected: int
) -> None:
    user = {
        Role.CUSTOMER: tenants.a_customer,
        Role.AGENT: tenants.a_agent,
        Role.ADMIN: tenants.a_admin,
    }[role]
    token = create_access_token(user_id=user.id, tenant_id=user.tenant_id, role=user.role)
    response = await role_client.get(path, headers=bearer(token))
    assert response.status_code == expected


@pytest.mark.parametrize("path", ["/customer", "/agent", "/admin"])
async def test_role_dependencies_require_authentication(
    role_client: httpx.AsyncClient, path: str
) -> None:
    assert (await role_client.get(path)).status_code == 401


async def test_role_comes_from_database_not_token(
    role_client: httpx.AsyncClient, tenants: TwoTenants
) -> None:
    customer = tenants.a_customer
    claims_admin = create_access_token(
        user_id=customer.id, tenant_id=customer.tenant_id, role="admin"
    )
    assert (await role_client.get("/admin", headers=bearer(claims_admin))).status_code == 403


async def test_demoted_user_loses_access_immediately(
    role_client: httpx.AsyncClient, tenants: TwoTenants, db_session: AsyncSession
) -> None:
    admin = tenants.a_admin
    token = create_access_token(user_id=admin.id, tenant_id=admin.tenant_id, role=admin.role)
    admin.role = Role.AGENT.value
    await db_session.flush()
    assert (await role_client.get("/admin", headers=bearer(token))).status_code == 403


# --- wrong role on real admin routes --------------------------------------------------------


@pytest.mark.parametrize("email", ["customer@alpha.example.com", "agent@alpha.example.com"])
async def test_non_admins_cannot_manage_agents(
    client: httpx.AsyncClient, tenants: TwoTenants, email: str
) -> None:
    token = await access_token_for(client, "alpha", email)
    listed = await client.get("/admin/agents", headers=bearer(token))
    created = await client.post(
        "/admin/agents",
        headers=bearer(token),
        json={"email": "new-agent@alpha.example.com", "password": PASSWORD},
    )
    assert listed.status_code == 403
    assert created.status_code == 403


async def test_admin_creates_agent_who_can_log_in(
    client: httpx.AsyncClient, tenants: TwoTenants
) -> None:
    token = await access_token_for(client, "alpha", "admin@alpha.example.com")
    created = await client.post(
        "/admin/agents",
        headers=bearer(token),
        json={"email": "New-Agent@alpha.example.com", "password": PASSWORD},
    )
    assert created.status_code == 201, created.text
    assert created.json()["role"] == "agent"

    response = await login(client, "alpha", "new-agent@alpha.example.com")
    assert response.status_code == 200
    assert response.json()["user"]["role"] == "agent"

    duplicate = await client.post(
        "/admin/agents",
        headers=bearer(token),
        json={"email": "new-agent@alpha.example.com", "password": PASSWORD},
    )
    assert duplicate.status_code == 409


@pytest.mark.parametrize(
    "extra", [{"role": "admin"}, {"tenant_id": "00000000-0000-0000-0000-000000000000"}]
)
async def test_create_agent_rejects_role_or_tenant_in_body(
    client: httpx.AsyncClient, tenants: TwoTenants, extra: dict[str, str]
) -> None:
    token = await access_token_for(client, "alpha", "admin@alpha.example.com")
    response = await client.post(
        "/admin/agents",
        headers=bearer(token),
        json={"email": "x@alpha.example.com", "password": PASSWORD} | extra,
    )
    assert response.status_code == 422


# --- cross-tenant access --------------------------------------------------------------------


async def test_admin_only_sees_own_tenants_agents(
    client: httpx.AsyncClient, tenants: TwoTenants
) -> None:
    token = await access_token_for(client, "alpha", "admin@alpha.example.com")
    response = await client.get("/admin/agents", headers=bearer(token))
    assert response.status_code == 200
    assert [agent["email"] for agent in response.json()] == ["agent@alpha.example.com"]


async def test_credentials_do_not_work_on_another_tenant(
    client: httpx.AsyncClient, tenants: TwoTenants
) -> None:
    response = await login(client, "beta", "admin@alpha.example.com")
    assert response.status_code == 401


async def test_same_email_in_two_tenants_are_separate_accounts(
    client: httpx.AsyncClient, tenants: TwoTenants, db_session: AsyncSession
) -> None:
    await make_user(db_session, tenants.b, "shared@example.com", Role.CUSTOMER, "beta-password-123")
    await make_user(db_session, tenants.a, "shared@example.com", Role.CUSTOMER)

    in_alpha = await login(client, "alpha", "shared@example.com")
    assert in_alpha.json()["user"]["tenant"]["slug"] == "alpha"
    assert (await login(client, "beta", "shared@example.com")).status_code == 401
    in_beta = await login(client, "beta", "shared@example.com", "beta-password-123")
    assert in_beta.json()["user"]["tenant"]["slug"] == "beta"
    assert in_alpha.json()["user"]["id"] != in_beta.json()["user"]["id"]


async def test_token_with_swapped_tenant_is_rejected(
    client: httpx.AsyncClient, tenants: TwoTenants
) -> None:
    forged = create_access_token(
        user_id=tenants.a_admin.id, tenant_id=tenants.b.id, role=Role.ADMIN.value
    )
    assert (await client.get("/auth/me", headers=bearer(forged))).status_code == 401
    assert (await client.get("/admin/agents", headers=bearer(forged))).status_code == 401


async def test_refresh_token_with_swapped_tenant_prefix_is_rejected(
    client: httpx.AsyncClient, tenants: TwoTenants
) -> None:
    token = refresh_cookie_value(await login(client, "alpha", "admin@alpha.example.com"))
    _, secret = token.split(".", 1)
    swapped = f"{tenants.b.id}.{secret}"
    response = await client.post("/auth/refresh", headers=with_refresh_cookie(swapped))
    assert response.status_code == 401


async def test_database_rejects_refresh_token_for_another_tenants_user(
    db_session: AsyncSession, tenants: TwoTenants
) -> None:
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await refresh_tokens.create(
                db_session,
                tenant_id=tenants.b.id,
                user_id=tenants.a_admin.id,
                token_hash="0" * 64,
                family_id=uuid.uuid4(),
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
