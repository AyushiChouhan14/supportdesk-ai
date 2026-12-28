"""X-Forwarded-For is only believed from trusted proxies, so per-IP limits can't be dodged
by sending a new address with every request."""

from ipaddress import ip_network

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.helpers import make_tenant, make_user

from app.core.client_ip import resolve_client_ip
from app.core.config import get_settings
from app.core.roles import Role
from app.main import app

PROXY = [ip_network("10.0.0.0/8"), ip_network("127.0.0.1/32")]


@pytest.mark.parametrize(
    ("peer", "forwarded", "trusted", "expected"),
    [
        # No trusted proxies: the header is ignored.
        ("203.0.113.5", ["198.51.100.1"], [], "203.0.113.5"),
        # Untrusted peer: the header is the client's own claim.
        ("203.0.113.5", ["198.51.100.1"], PROXY, "203.0.113.5"),
        # Trusted peer: the right-most untrusted address is the client.
        ("10.0.0.2", ["198.51.100.1"], PROXY, "198.51.100.1"),
        ("10.0.0.2", ["1.2.3.4, 198.51.100.1, 10.0.0.9"], PROXY, "198.51.100.1"),
        ("10.0.0.2", ["1.2.3.4", "198.51.100.1"], PROXY, "198.51.100.1"),
        # Only proxies in the chain: the furthest one is as close to the client as we get.
        ("10.0.0.2", ["10.0.0.7, 10.0.0.9"], PROXY, "10.0.0.7"),
        # Garbage stops the walk; nothing left of it is believed.
        ("10.0.0.2", ["198.51.100.1, not-an-ip"], PROXY, "10.0.0.2"),
        ("10.0.0.2", ["198.51.100.1, not-an-ip, 10.0.0.9"], PROXY, "10.0.0.9"),
        # No header behind a proxy: the proxy's address.
        ("10.0.0.2", [], PROXY, "10.0.0.2"),
        # IPv6 is normalised.
        ("10.0.0.2", ["2001:DB8::1"], PROXY, "2001:db8::1"),
        (None, ["198.51.100.1"], PROXY, "unknown"),
    ],
)
def test_resolve_client_ip(
    peer: str | None, forwarded: list[str], trusted: list, expected: str
) -> None:
    assert resolve_client_ip(peer, forwarded, trusted) == expected


def test_trusted_proxies_must_parse() -> None:
    settings = get_settings()
    with pytest.raises(ValueError):
        type(settings)(**{**settings.model_dump(), "trusted_proxy_ips": "10.0.0.0/8, nonsense"})
    parsed = settings.model_copy(update={"trusted_proxy_ips": "10.0.0.0/8, ::1"})
    assert [str(n) for n in parsed.trusted_proxy_networks] == ["10.0.0.0/8", "::1/128"]


async def test_login_ip_limit_ignores_spoofed_headers_without_a_trusted_proxy(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    tenant = await make_tenant(db_session, "ip-limit")
    await make_user(db_session, tenant, "c@ip-limit.test", Role.CUSTOMER)
    await db_session.commit()
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"login_ip_max_attempts": 2, "trusted_proxy_ips": ""}
    )
    statuses = []
    for n in range(3):
        response = await client.post(
            "/auth/login",
            json={"tenant_slug": "ip-limit", "email": f"x{n}@ip-limit.test", "password": "nope"},
            headers={"X-Forwarded-For": f"192.0.2.{n}"},
        )
        statuses.append(response.status_code)
    assert statuses == [401, 401, 429]


async def test_login_ip_limit_uses_the_client_address_behind_a_trusted_proxy(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    tenant = await make_tenant(db_session, "ip-proxy")
    await make_user(db_session, tenant, "c@ip-proxy.test", Role.CUSTOMER)
    await db_session.commit()
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"login_ip_max_attempts": 2, "trusted_proxy_ips": "127.0.0.1"}
    )

    async def attempt(ip: str, n: int) -> int:
        response = await client.post(
            "/auth/login",
            json={"tenant_slug": "ip-proxy", "email": f"x{n}@ip-proxy.test", "password": "nope"},
            headers={"X-Forwarded-For": ip},
        )
        return response.status_code

    assert [await attempt("198.51.100.1", n) for n in range(3)] == [401, 401, 429]
    assert await attempt("198.51.100.2", 9) == 401
