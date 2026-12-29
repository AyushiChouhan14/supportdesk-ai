"""Set up an isolated database and drive 100 concurrent chat users against a local API."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

import httpx
from alembic import command
from alembic.config import Config
from redis import Redis
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine.url import make_url

from app.core.config import ROOT_DIR, Settings
from app.core.roles import Role
from app.core.security import hash_password
from app.core.storage import get_storage
from app.db.seed import seed
from app.models import Tenant, User
from evaluation.chunkers import rechunk_tenant
from loadtest.config import DATA_DIR, LOAD_DB_SUFFIX, RESULTS_PATH, LoadConfigError, LoadTargets

BACKEND_DIR = ROOT_DIR / "backend"
USERS = 100
PORT = 8010
QUESTION = "Can I return innerwear?"
TIMEOUT_SECONDS = 90.0


@dataclass
class Sample:
    user: str
    login_ms: float | None
    chat_ms: float | None
    total_ms: float
    login_status: int | None
    chat_status: int | None
    error: str | None
    limit: str | None


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def reset_database(targets: LoadTargets) -> None:
    url = make_url(targets.database_url)
    name = url.database or ""
    if not name.endswith(LOAD_DB_SUFFIX):
        raise LoadConfigError(f"Refusing to reset {name!r}")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            connection.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.attributes["database_url"] = targets.database_url
    command.upgrade(alembic_cfg, "head")
    shutil.rmtree(targets.upload_dir, ignore_errors=True)
    targets.upload_dir.mkdir(parents=True, exist_ok=True)


def flush_redis(redis_url: str) -> None:
    client = Redis.from_url(redis_url)
    try:
        client.flushdb()
    finally:
        client.close()


async def seed_and_prepare(settings: Settings) -> list[str]:
    from app.db.session import SessionLocal
    from app.llm.embeddings import get_embedder

    async with SessionLocal() as session:
        await seed(session, settings, storage=get_storage(settings))
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
        if tenant is None:
            raise LoadConfigError("drapeo was not seeded")
        password = settings.seed_demo_password
        if password is None:
            raise LoadConfigError("SEED_DEMO_PASSWORD must be set")
        password_hash = hash_password(password.get_secret_value())
        emails = [f"loaduser{i:03d}@drapeo.demo" for i in range(USERS)]
        for email in emails:
            session.add(
                User(
                    tenant_id=tenant.id,
                    email=email,
                    password_hash=password_hash,
                    role=Role.CUSTOMER,
                )
            )
        await session.commit()
        embedder = get_embedder(settings)
        for slug in ("drapeo", "saanjh"):
            store = await session.scalar(select(Tenant).where(Tenant.slug == slug))
            assert store is not None
            await rechunk_tenant(session, get_storage(settings), embedder, store.id, "headings")
    return emails


def start_api(extra_env: dict[str, str], log_name: str) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env.update(extra_env)
    env["LLM_PROVIDER"] = "mock"
    env["LLM_MOCK_TOKEN_DELAY_SECONDS"] = "0"
    # A PIPE that nobody reads fills and blocks the API once logging grows past the
    # kernel buffer, which looks like a hung server under 100 concurrent chats.
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_path = DATA_DIR / log_name
    log_file = log_path.open("wb")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "app.server",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
        ],
        cwd=BACKEND_DIR,
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    process._loadtest_log = log_file  # type: ignore[attr-defined]
    deadline = time.time() + 60
    while time.time() < deadline:
        if process.poll() is not None:
            stop_api(process)
            err = log_path.read_text(errors="replace")
            raise LoadConfigError(f"Load-test API exited before becoming ready: {err[-2000:]}")
        try:
            response = httpx.get(f"http://127.0.0.1:{PORT}/health", timeout=1.0)
            if response.status_code == 200:
                return process
        except httpx.HTTPError:
            time.sleep(0.2)
    stop_api(process)
    raise LoadConfigError("Load-test API did not become ready")


def stop_api(process: subprocess.Popen[bytes]) -> None:
    log_file = getattr(process, "_loadtest_log", None)
    try:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    finally:
        if log_file is not None:
            log_file.close()


def _limit_name(status: int | None, detail: str | None) -> str | None:
    if status != 429:
        return None
    text = (detail or "").lower()
    if "too quickly" in text:
        return "chat_messages_per_customer"
    if "too many requests from your network" in text:
        return "api_requests_per_ip"
    return "login_or_other_429"


async def one_user(
    client: httpx.AsyncClient, email: str, password: str, start: asyncio.Event
) -> Sample:
    await start.wait()
    started = time.perf_counter()
    login_ms = chat_ms = None
    login_status = chat_status = None
    try:
        login_started = time.perf_counter()
        login = await client.post(
            "/auth/login",
            json={"tenant_slug": "drapeo", "email": email, "password": password},
        )
        login_ms = (time.perf_counter() - login_started) * 1000
        login_status = login.status_code
        if login.status_code != 200:
            detail = _detail(login)
            return Sample(
                email,
                login_ms,
                None,
                (time.perf_counter() - started) * 1000,
                login_status,
                None,
                detail or f"login HTTP {login.status_code}",
                _limit_name(login.status_code, detail),
            )
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        conversation = await client.post("/conversations", headers=headers)
        if conversation.status_code not in (200, 201):
            detail = _detail(conversation)
            return Sample(
                email,
                login_ms,
                None,
                (time.perf_counter() - started) * 1000,
                login_status,
                conversation.status_code,
                detail or f"conversation HTTP {conversation.status_code}",
                _limit_name(conversation.status_code, detail),
            )
        conversation_id = conversation.json()["id"]
        chat_started = time.perf_counter()
        async with client.stream(
            "POST",
            f"/conversations/{conversation_id}/messages",
            headers=headers,
            json={"content": QUESTION},
        ) as response:
            chat_status = response.status_code
            body = (await response.aread()).decode()
        chat_ms = (time.perf_counter() - chat_started) * 1000
        if chat_status != 200:
            detail = _detail_from_body(body)
            return Sample(
                email,
                login_ms,
                chat_ms,
                (time.perf_counter() - started) * 1000,
                login_status,
                chat_status,
                detail or f"chat HTTP {chat_status}",
                _limit_name(chat_status, detail),
            )
        if "event: error" in body or "event: done" not in body:
            return Sample(
                email,
                login_ms,
                chat_ms,
                (time.perf_counter() - started) * 1000,
                login_status,
                chat_status,
                "chat stream failed",
                None,
            )
        return Sample(
            email,
            login_ms,
            chat_ms,
            (time.perf_counter() - started) * 1000,
            login_status,
            chat_status,
            None,
            None,
        )
    except Exception as exc:  # noqa: BLE001 - load test records every failure
        return Sample(
            email,
            login_ms,
            chat_ms,
            (time.perf_counter() - started) * 1000,
            login_status,
            chat_status,
            f"{type(exc).__name__}: {exc}",
            None,
        )


def _detail(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200] or None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    return str(detail) if detail is not None else None


def _detail_from_body(body: str) -> str | None:
    try:
        payload = json.loads(body)
    except ValueError:
        return body[:200] or None
    if isinstance(payload, dict) and "detail" in payload:
        return str(payload["detail"])
    return None


async def run_burst(emails: list[str], password: str) -> list[Sample]:
    limits = httpx.Limits(max_connections=USERS + 10, max_keepalive_connections=USERS + 10)
    timeout = httpx.Timeout(TIMEOUT_SECONDS)
    start = asyncio.Event()
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{PORT}", limits=limits, timeout=timeout
    ) as client:
        warmup = await client.post(
            "/auth/login",
            json={
                "tenant_slug": "drapeo",
                "email": "customer@drapeo.demo",
                "password": password,
            },
        )
        warmup.raise_for_status()
        token = warmup.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        conversation = await client.post("/conversations", headers=headers)
        conversation.raise_for_status()
        async with client.stream(
            "POST",
            f"/conversations/{conversation.json()['id']}/messages",
            headers=headers,
            json={"content": QUESTION},
        ) as response:
            await response.aread()
        tasks = [asyncio.create_task(one_user(client, email, password, start)) for email in emails]
        start.set()
        return list(await asyncio.gather(*tasks))


def summarize(samples: list[Sample]) -> dict[str, Any]:
    errors = [s for s in samples if s.error]
    chat_ok = [s.chat_ms for s in samples if s.chat_ms is not None and s.error is None]
    login_ok = [s.login_ms for s in samples if s.login_ms is not None and s.login_status == 200]
    totals = [s.total_ms for s in samples]
    limits = Counter(s.limit for s in samples if s.limit)
    statuses = Counter(
        status
        for sample in samples
        for status in (sample.login_status, sample.chat_status)
        if status is not None
    )
    error_counts = Counter(s.error or "unknown" for s in errors)
    return {
        "users": len(samples),
        "errors": len(errors),
        "error_rate": len(errors) / len(samples) if samples else 0,
        "chat_p50_ms": percentile(chat_ok, 50),
        "chat_p95_ms": percentile(chat_ok, 95),
        "login_p50_ms": percentile(login_ok, 50),
        "login_p95_ms": percentile(login_ok, 95),
        "total_p50_ms": percentile(totals, 50),
        "total_p95_ms": percentile(totals, 95),
        "limits_hit": dict(limits),
        "status_counts": {str(k): v for k, v in sorted(statuses.items())},
        "error_counts": dict(error_counts),
        "error_examples": [s.error for s in errors[:8]],
    }


def _fmt_ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f} ms"


def write_report(payload: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "results.json").write_text(json.dumps(payload, indent=2))
    default = payload["default_limits"]
    raised = payload["raised_ip_limits"]
    lines = [
        "# Load test",
        "",
        "Generated by `python -m loadtest`. The run uses the mock LLM, a separate "
        "`*_load` database, Redis database 13, and never calls Groq.",
        "",
        f"- Started: {payload['started_at']}",
        f"- Code: `{payload['commit']}`",
        f"- Users: {USERS} concurrent customers, each signing in and asking `{QUESTION}`",
        "- Mock token delay: 0 seconds",
        "",
        "## Default per-IP limits",
        "",
        "Login allows 30 attempts per IP per 15 minutes. The API allows 300 requests "
        "per IP per minute. All 100 users share `127.0.0.1`.",
        "",
        f"- Error rate: {default['error_rate']:.1%} ({default['errors']} of {default['users']})",
        f"- Login p50 / p95 (successful logins): {_fmt_ms(default['login_p50_ms'])} / "
        f"{_fmt_ms(default['login_p95_ms'])}",
        f"- Chat p50 / p95 (successful turns): {_fmt_ms(default['chat_p50_ms'])} / "
        f"{_fmt_ms(default['chat_p95_ms'])}",
        f"- End-to-end p50 / p95 (every user, including 429s): "
        f"{_fmt_ms(default['total_p50_ms'])} / {_fmt_ms(default['total_p95_ms'])}",
        f"- Limits hit: {default['limits_hit'] or 'none'}",
        f"- Status counts: {default['status_counts']}",
        f"- Errors: {default.get('error_counts') or 'none'}",
        "",
        "## Raised per-IP limits",
        "",
        "For this run only, `LOGIN_IP_MAX_ATTEMPTS` was 1000 and "
        "`API_REQUESTS_PER_IP_PER_MINUTE` was 10000, so 100 users on one address could "
        "reach the chat path. Per-customer chat limits stayed at 20 messages per 5 minutes. "
        "The SQLAlchemy pool and the embedding thread lock were left at their defaults.",
        "",
        f"- Error rate: {raised['error_rate']:.1%} ({raised['errors']} of {raised['users']})",
        f"- Login p50 / p95: {_fmt_ms(raised['login_p50_ms'])} / {_fmt_ms(raised['login_p95_ms'])}",
        f"- Chat p50 / p95 (successful turns): {_fmt_ms(raised['chat_p50_ms'])} / "
        f"{_fmt_ms(raised['chat_p95_ms'])}",
        f"- End-to-end p50 / p95 (every user): {_fmt_ms(raised['total_p50_ms'])} / "
        f"{_fmt_ms(raised['total_p95_ms'])}",
        f"- Limits hit: {raised['limits_hit'] or 'none'}",
        f"- Status counts: {raised['status_counts']}",
        f"- Errors: {raised.get('error_counts') or 'none'}",
        "",
    ]
    RESULTS_PATH.write_text("\n".join(lines))
