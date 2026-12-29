"""Starts the API with uvicorn: ``python -m app.server``. Used by `make dev` and the image.

uvicorn's own proxy-header handling is switched off. By default it believes
X-Forwarded-For from 127.0.0.1 and rewrites the client address before the app sees it,
so anyone sending through a Next.js server on the same host could pick their own address
for every per-IP limit. Client addresses are resolved only by app.core.client_ip, from
TRUSTED_PROXY_IPS.
"""

import argparse
import os
from typing import Any

import uvicorn


def server_options() -> dict[str, Any]:
    return {
        "proxy_headers": False,
        "forwarded_allow_ips": "",
        "server_header": False,
        # Longer than any proxy's idle timeout in front of it, so the proxy closes first.
        "timeout_keep_alive": 75,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.server")
    parser.add_argument("--host", default=os.environ.get("API_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("API_PORT", "8000")))
    parser.add_argument("--workers", type=int, default=int(os.environ.get("API_WORKERS", "1")))
    parser.add_argument("--reload", action="store_true", help="Restart on code changes (dev)")
    args = parser.parse_args(argv)
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        workers=None if args.reload else args.workers,
        reload=args.reload,
        **server_options(),
    )


if __name__ == "__main__":
    main()
