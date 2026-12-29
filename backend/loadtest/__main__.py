"""python -m loadtest — 100 concurrent mock-LLM users on a separate *_load database."""

import asyncio
import subprocess
import sys
from datetime import UTC, datetime

from app.core.config import get_settings
from loadtest.config import LoadConfigError, LoadSettings, prepare_environment, resolve_targets
from loadtest.run import (
    flush_redis,
    reset_database,
    run_burst,
    seed_and_prepare,
    start_api,
    stop_api,
    summarize,
    write_report,
)


def _commit() -> str:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return f"{sha} plus uncommitted files" if dirty else sha


async def _setup() -> tuple[list[str], str]:
    settings = get_settings()
    emails = await seed_and_prepare(settings)
    password = settings.seed_demo_password
    assert password is not None
    return emails, password.get_secret_value()


def main() -> int:
    base = get_settings()
    try:
        targets = resolve_targets(base, LoadSettings())
        prepare_environment(targets)
        print(f"Resetting {targets.database_name} ...")
        reset_database(targets)
        flush_redis(targets.redis_url)
        emails, password = asyncio.run(_setup())
        print(f"Seeded {len(emails)} load-test customers. Starting API on :8010 ...")

        flush_redis(targets.redis_url)
        default_api = start_api({}, "api-default.log")
        try:
            print("Running 100 concurrent users with default per-IP limits ...")
            default_samples = asyncio.run(run_burst(emails, password))
        finally:
            stop_api(default_api)

        flush_redis(targets.redis_url)
        raised_api = start_api(
            {
                "LOGIN_IP_MAX_ATTEMPTS": "1000",
                "API_REQUESTS_PER_IP_PER_MINUTE": "10000",
            },
            "api-raised.log",
        )
        try:
            print("Running 100 concurrent users with raised per-IP limits ...")
            raised_samples = asyncio.run(run_burst(emails, password))
        finally:
            stop_api(raised_api)

        payload = {
            "started_at": datetime.now(UTC).isoformat(),
            "commit": _commit(),
            "default_limits": summarize(default_samples),
            "raised_ip_limits": summarize(raised_samples),
        }
        write_report(payload)
        print(f"Wrote {RESULTS_PATH_SAFE()}")
        print("Default limits:", payload["default_limits"])
        print("Raised IP limits:", payload["raised_ip_limits"])
        return 0
    except LoadConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def RESULTS_PATH_SAFE() -> str:
    from loadtest.config import RESULTS_PATH

    return str(RESULTS_PATH)


if __name__ == "__main__":
    sys.exit(main())
