"""X-Forwarded-For is only believed from trusted proxies, so per-IP limits can't be dodged
by sending a new address with every request."""

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_network
from typing import Any

import httpx
import pytest
import uvicorn
from sqlalchemy.ext.asyncio import AsyncSession
from tests.helpers import make_tenant, make_user

from app.core.client_ip import limit_bucket, resolve_client_ip
from app.core.config import get_settings
from app.core.roles import Role
from app.main import app
from app.server import main as server_main
from app.server import server_options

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
        # IPv4 written as IPv6 (Node on a dual-stack socket) is the same address: a mapped
        # proxy is still trusted, and a mapped client isn't a second client.
        ("::ffff:10.0.0.2", ["198.51.100.1"], PROXY, "198.51.100.1"),
        ("10.0.0.2", ["::ffff:198.51.100.1"], PROXY, "198.51.100.1"),
        ("::ffff:203.0.113.5", ["198.51.100.1"], PROXY, "203.0.113.5"),
        ("10.0.0.2", ["198.51.100.1, ::ffff:10.0.0.9"], PROXY, "198.51.100.1"),
    ],
)
def test_resolve_client_ip(
    peer: str | None, forwarded: list[str], trusted: list, expected: str
) -> None:
    assert resolve_client_ip(peer, forwarded, trusted) == expected


def test_ipv6_clients_are_limited_per_64() -> None:
    assert limit_bucket("2001:db8:1:2:aaaa::1") == "2001:db8:1:2::/64"
    assert limit_bucket("2001:db8:1:2:ffff::9") == limit_bucket("2001:db8:1:2::1")
    assert limit_bucket("2001:db8:1:3::1") != limit_bucket("2001:db8:1:2::1")
    assert limit_bucket("203.0.113.5") == "203.0.113.5"
    assert limit_bucket("unknown") == "unknown"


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


async def test_ipv6_addresses_in_one_64_share_a_login_limit(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    tenant = await make_tenant(db_session, "ip-six")
    await make_user(db_session, tenant, "c@ip-six.test", Role.CUSTOMER)
    await db_session.commit()
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"login_ip_max_attempts": 2, "trusted_proxy_ips": "127.0.0.1"}
    )
    statuses = []
    for n in range(3):
        response = await client.post(
            "/auth/login",
            json={"tenant_slug": "ip-six", "email": f"x{n}@ip-six.test", "password": "nope"},
            headers={"X-Forwarded-For": f"2001:db8:5:6::{n + 1:x}"},
        )
        statuses.append(response.status_code)
    assert statuses == [401, 401, 429]


# --- Through a real uvicorn server --------------------------------------------------------
# The tests above call the app directly. These run it on a socket with the options the
# API is started with (app.server), the way Next.js on the same host reaches it.


@asynccontextmanager
async def serve(options: dict[str, Any]) -> AsyncIterator[str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning", **options))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task
        sock.close()


async def spoofed_logins(db_session: AsyncSession, slug: str, options: dict[str, Any]) -> list:
    """Three failed logins from 127.0.0.1, each claiming a different X-Forwarded-For."""
    tenant = await make_tenant(db_session, slug)
    await make_user(db_session, tenant, f"c@{slug}.test", Role.CUSTOMER)
    await db_session.commit()
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"login_ip_max_attempts": 2, "trusted_proxy_ips": ""}
    )
    async with serve(options) as url, httpx.AsyncClient(base_url=url) as real:
        return [
            (
                await real.post(
                    "/auth/login",
                    json={"tenant_slug": slug, "email": f"x{n}@{slug}.test", "password": "nope"},
                    headers={"X-Forwarded-For": f"192.0.2.{n}"},
                )
            ).status_code
            for n in range(3)
        ]


async def test_the_api_server_ignores_a_spoofed_header_from_localhost(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    assert await spoofed_logins(db_session, "ip-real", server_options()) == [401, 401, 429]


async def test_uvicorn_defaults_would_have_believed_the_spoofed_header(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    # Why app.server turns proxy headers off: with uvicorn's defaults, a client talking
    # through a proxy on 127.0.0.1 gets a fresh limit for every address it makes up.
    assert await spoofed_logins(db_session, "ip-default", {}) == [401, 401, 401]


def test_the_server_entry_point_uses_these_options(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda target, **kwargs: calls.append(kwargs))
    server_main(["--host", "0.0.0.0", "--port", "9000", "--workers", "2"])
    [kwargs] = calls
    assert kwargs["proxy_headers"] is False and kwargs["forwarded_allow_ips"] == ""
    assert (kwargs["host"], kwargs["port"], kwargs["workers"]) == ("0.0.0.0", 9000, 2)
