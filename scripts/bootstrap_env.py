"""Create .env from .env.example, replacing every change-me with a random secret."""

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / ".env.example"
TARGET = ROOT / ".env"


def main() -> int:
    force = "--force" in sys.argv
    if TARGET.exists() and not force:
        print(".env already exists; leaving it unchanged (use --force to regenerate)")
        return 0

    db_password = secrets.token_urlsafe(24)
    lines = []
    for line in EXAMPLE.read_text().splitlines():
        if line.startswith("SECRET_KEY="):
            line = f"SECRET_KEY={secrets.token_urlsafe(48)}"
        elif line.startswith("SEED_DEMO_PASSWORD="):
            line = f"SEED_DEMO_PASSWORD={secrets.token_urlsafe(12)}"
        elif not line.startswith("#"):
            line = line.replace("change-me", db_password)
        lines.append(line)

    TARGET.write_text("\n".join(lines) + "\n")
    TARGET.chmod(0o600)
    print("Wrote .env with generated secrets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
