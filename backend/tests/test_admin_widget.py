"""Admins manage where their store's widget may be embedded. The origins go straight into
a Content-Security-Policy header, so anything but a plain origin is refused."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.helpers import bearer, make_tenant, make_user

from app.core.roles import Role
from app.core.security import create_access_token
from app.core.widget import MAX_ALLOWED_ORIGINS, normalize_origin
from app.models import Tenant, User


def token_for(user: User) -> str:
    return create_access_token(user_id=user.id, tenant_id=user.tenant_id, role=user.role)


@pytest.fixture()
async def stores(db_session: AsyncSession) -> dict[str, User | Tenant]:
    tenant = await make_tenant(db_session, "wset-a")
    other = await make_tenant(db_session, "wset-b")
    people = {
        "tenant": tenant,
        "other": other,
        "admin": await make_user(db_session, tenant, "admin@wset-a.test", Role.ADMIN),
        "agent": await make_user(db_session, tenant, "agent@wset-a.test", Role.AGENT),
        "customer": await make_user(db_session, tenant, "c@wset-a.test", Role.CUSTOMER),
        "other_admin": await make_user(db_session, other, "admin@wset-b.test", Role.ADMIN),
    }
    await db_session.commit()
    return people


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://Shop.Example.com", "https://shop.example.com"),
        ("https://shop.example.com/", "https://shop.example.com"),
        ("https://shop.example.com:443", "https://shop.example.com"),
        ("http://localhost:8080", "http://localhost:8080"),
        ("http://127.0.0.1:80", "http://127.0.0.1"),
        ("  https://a-b.example.in  ", "https://a-b.example.in"),
    ],
)
def test_origins_are_normalized(raw: str, expected: str) -> None:
    assert normalize_origin(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "shop.example.com",
        "*",
        "https://*.example.com",
        "javascript:alert(1)",
        "ftp://shop.example.com",
        "https://shop.example.com/path",
        "https://shop.example.com?x=1",
        "https://shop.example.com#top",
        "https://user:pass@shop.example.com",
        "https://shop.example.com:0",
        "https://shop.example.com:99999",
        "https://shop example.com",
        "https://shop.example.com; script-src *",
        "https://shop.example.com 'unsafe-inline'",
        "https://" + "a" * 200 + ".com",
    ],
)
def test_anything_but_a_plain_origin_is_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_origin(raw)


async def test_admin_reads_and_updates_the_widget_settings(
    client: httpx.AsyncClient, stores: dict
) -> None:
    headers = bearer(token_for(stores["admin"]))
    current = await client.get("/admin/widget", headers=headers)
    assert current.status_code == 200
    assert current.json()["widget_key"] == stores["tenant"].widget_key
    assert current.json()["allowed_origins"] == []
    assert current.headers["cache-control"] == "private, no-store"

    updated = await client.put(
        "/admin/widget",
        headers=headers,
        json={
            "allowed_origins": [
                "https://Shop.Example.com/",
                "https://shop.example.com",
                "http://localhost:8080",
            ]
        },
    )
    assert updated.status_code == 200
    assert updated.json()["allowed_origins"] == [
        "https://shop.example.com",
        "http://localhost:8080",
    ]
    config = await client.get(f"/widget/config/{stores['tenant'].widget_key}")
    assert config.json()["allowed_origins"] == updated.json()["allowed_origins"]

    cleared = await client.put("/admin/widget", headers=headers, json={"allowed_origins": []})
    assert cleared.json()["allowed_origins"] == []


async def test_bad_origins_are_refused_and_nothing_changes(
    client: httpx.AsyncClient, stores: dict
) -> None:
    headers = bearer(token_for(stores["admin"]))
    await client.put(
        "/admin/widget", headers=headers, json={"allowed_origins": ["https://ok.example"]}
    )
    for body in (
        {"allowed_origins": ["https://ok.example", "https://evil.example/path"]},
        {"allowed_origins": [f"https://s{n}.example" for n in range(MAX_ALLOWED_ORIGINS + 1)]},
        {"allowed_origins": ["https://ok.example"], "widget_key": "attacker-chosen-key-123"},
        {"allowed_origins": "https://ok.example"},
    ):
        response = await client.put("/admin/widget", headers=headers, json=body)
        assert response.status_code == 422, body
    current = await client.get("/admin/widget", headers=headers)
    assert current.json()["allowed_origins"] == ["https://ok.example"]
    assert current.json()["widget_key"] == stores["tenant"].widget_key


@pytest.mark.parametrize("role", ["agent", "customer"])
async def test_only_admins_manage_the_widget(
    client: httpx.AsyncClient, stores: dict, role: str
) -> None:
    headers = bearer(token_for(stores[role]))
    assert (await client.get("/admin/widget", headers=headers)).status_code == 403
    response = await client.put(
        "/admin/widget", headers=headers, json={"allowed_origins": ["https://evil.example"]}
    )
    assert response.status_code == 403
    assert (await client.get("/admin/widget")).status_code == 401


async def test_an_admin_only_changes_their_own_store(
    client: httpx.AsyncClient, stores: dict
) -> None:
    response = await client.put(
        "/admin/widget",
        headers=bearer(token_for(stores["other_admin"])),
        json={"allowed_origins": ["https://b.example"]},
    )
    assert response.status_code == 200
    assert response.json()["widget_key"] == stores["other"].widget_key
    mine = await client.get("/admin/widget", headers=bearer(token_for(stores["admin"])))
    assert mine.json()["allowed_origins"] == []
    config = await client.get(f"/widget/config/{stores['tenant'].widget_key}")
    assert config.json()["allowed_origins"] == []
