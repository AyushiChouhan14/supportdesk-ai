"""The embeddable chat widget: shared rules.

A store's site loads ``/widget.js`` with the store's public widget key. The script opens
an iframe on this app, which the browser only renders on the store's allowed origins
(``Content-Security-Policy: frame-ancestors``). Guests there get policy answers only.
"""

import re
from urllib.parse import urlsplit

MAX_ALLOWED_ORIGINS = 20
MAX_ORIGIN_CHARS = 200
GUEST_TOKEN_TYPE = "guest"

_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_origin(raw: str) -> str:
    """``scheme://host[:port]`` in lower case, without a default port.

    Raises ValueError with a message for the admin. No paths, wildcards, credentials or
    other schemes: the value goes straight into a CSP header.
    """
    value = raw.strip()
    if not value:
        raise ValueError("Enter an origin such as https://shop.example.com")
    if len(value) > MAX_ORIGIN_CHARS:
        raise ValueError(f"Origins can be at most {MAX_ORIGIN_CHARS} characters")
    parts = urlsplit(value.lower())
    if parts.scheme not in _DEFAULT_PORTS:
        raise ValueError(f"{raw.strip()} must start with https:// or http://")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{raw.strip()} can't contain a user name or password")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(f"{raw.strip()} must be an origin only, without a path")
    host = parts.hostname or ""
    if not _HOST.fullmatch(host):
        raise ValueError(f"{raw.strip()} doesn't have a valid host name")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{raw.strip()} has an invalid port") from exc
    if port == 0:
        raise ValueError(f"{raw.strip()} has an invalid port")
    if port is None or port == _DEFAULT_PORTS[parts.scheme]:
        return f"{parts.scheme}://{host}"
    return f"{parts.scheme}://{host}:{port}"


def normalize_origins(raw: list[str]) -> list[str]:
    """Normalized, without duplicates, in the order given."""
    origins: list[str] = []
    for value in raw:
        origin = normalize_origin(value)
        if origin not in origins:
            origins.append(origin)
    if len(origins) > MAX_ALLOWED_ORIGINS:
        raise ValueError(f"Add at most {MAX_ALLOWED_ORIGINS} origins")
    return origins
