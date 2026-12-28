"""The client's IP address for rate limits.

``X-Forwarded-For`` is only believed when the connection comes from a trusted proxy
(``TRUSTED_PROXY_IPS``); otherwise anyone could send a new address with every request
and dodge per-IP limits. Behind trusted proxies, the client is the right-most address in
the chain that isn't one of them: entries to its left were written by the client.
"""

from collections.abc import Sequence
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address

Network = IPv4Network | IPv6Network


def _parse(raw: str) -> IPv4Address | IPv6Address | None:
    try:
        return ip_address(raw.strip())
    except ValueError:
        return None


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
