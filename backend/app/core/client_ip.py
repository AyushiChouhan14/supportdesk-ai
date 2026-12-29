"""The client's IP address for rate limits.

``X-Forwarded-For`` is only believed when the connection comes from a trusted proxy
(``TRUSTED_PROXY_IPS``); otherwise anyone could send a new address with every request
and dodge per-IP limits. Behind trusted proxies, the client is the right-most address in
the chain that isn't one of them: entries to its left were written by the client.

uvicorn's proxy-header handling must stay off (app.server), or it rewrites the connecting
address from the header before this code runs.
"""

from collections.abc import Sequence
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address

Network = IPv4Network | IPv6Network

# One IPv6 subscriber usually gets a whole /64, so each address in it isn't a new client.
IPV6_LIMIT_PREFIX = 64


def _parse(raw: str) -> IPv4Address | IPv6Address | None:
    try:
        address = ip_address(raw.strip())
    except ValueError:
        return None
    # Node (Next.js) writes IPv4 peers as ::ffff:a.b.c.d on a dual-stack socket.
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _trusted(address: IPv4Address | IPv6Address, networks: Sequence[Network]) -> bool:
    return any(address in network for network in networks)


def resolve_client_ip(
    peer: str | None, forwarded_for: Sequence[str], trusted: Sequence[Network]
) -> str:
    """``peer`` is the connecting address; ``forwarded_for`` the X-Forwarded-For headers."""
    peer_address = _parse(peer or "")
    if peer_address is None:
        return peer or "unknown"
    if not trusted or not _trusted(peer_address, trusted):
        return str(peer_address)
    chain = [part for header in forwarded_for for part in header.split(",") if part.strip()]
    client = peer_address
    for raw in reversed(chain):
        address = _parse(raw)
        if address is None:
            # A garbled hop: nothing to its left can be trusted either.
            break
        client = address
        if not _trusted(address, trusted):
            break
    return str(client)


def limit_bucket(client_ip: str) -> str:
    """What per-IP limits count: the address itself, or its /64 for IPv6."""
    address = _parse(client_ip)
    if isinstance(address, IPv6Address):
        return str(IPv6Network((address, IPV6_LIMIT_PREFIX), strict=False))
    return client_ip
