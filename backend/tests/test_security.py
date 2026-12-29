import asyncio
import base64
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import ValidationError

from app.core import security
from app.core.config import Settings, get_settings
from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_password_async,
    hash_refresh_token,
    new_refresh_token,
    parse_refresh_token,
    reset_password_hash_slots,
    verify_password,
    verify_password_async,
)


def test_passwords_are_hashed_with_argon2id() -> None:
    hashed = hash_password("a-long-password-123")
    assert hashed.startswith("$argon2id$")
    assert verify_password("a-long-password-123", hashed)
    assert not verify_password("wrong-password-123", hashed)


def test_verify_password_rejects_garbage_hash() -> None:
    assert not verify_password("anything", "not-a-hash")


async def test_async_password_helpers_match_the_sync_ones() -> None:
    hashed = await hash_password_async("a-long-password-123")
    assert hashed.startswith("$argon2id$")
    assert await verify_password_async("a-long-password-123", hashed)
    assert not await verify_password_async("wrong-password-123", hashed)


async def test_password_hashing_does_not_block_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()

    def slow_hash(password: str) -> str:
        started.set()
        time.sleep(0.2)
        return "hashed"

    monkeypatch.setattr(security, "hash_password", slow_hash)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while not started.wait(timeout=0):
            await asyncio.sleep(0)
        deadline = time.perf_counter() + 0.15
        while time.perf_counter() < deadline:
            ticks += 1
            await asyncio.sleep(0.01)

    await asyncio.gather(hash_password_async("secret"), ticker())
    assert ticks >= 5


async def test_password_hashing_respects_the_concurrency_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = 0
    peak = 0
    guard = threading.Lock()

    def tracking_hash(password: str) -> str:
        nonlocal current, peak
        with guard:
            current += 1
            peak = max(peak, current)
        time.sleep(0.05)
        with guard:
            current -= 1
        return "hashed"

    monkeypatch.setattr(
        security,
        "get_settings",
        lambda: get_settings().model_copy(update={"password_hash_max_concurrency": 2}),
    )
    monkeypatch.setattr(security, "hash_password", tracking_hash)
    reset_password_hash_slots()
    try:
        await asyncio.gather(*[hash_password_async(f"password-{index}") for index in range(6)])
    finally:
        reset_password_hash_slots()
    assert peak == 2


def _claims() -> dict[str, uuid.UUID | str]:
    return {"user_id": uuid.uuid4(), "tenant_id": uuid.uuid4(), "role": "agent"}


def test_access_token_round_trip() -> None:
    claims = _claims()
    decoded = decode_access_token(create_access_token(**claims))  # type: ignore[arg-type]
    assert decoded.user_id == claims["user_id"]
    assert decoded.tenant_id == claims["tenant_id"]
    assert decoded.role == "agent"


def test_expired_access_token_is_rejected() -> None:
    issued = datetime.now(UTC) - timedelta(seconds=get_settings().access_token_ttl_seconds + 5)
    token = create_access_token(**_claims(), now=issued)  # type: ignore[arg-type]
    with pytest.raises(InvalidTokenError) as exc_info:
        decode_access_token(token)
    assert exc_info.value.reason == "expired"


def _payload(**overrides: object) -> dict[str, object]:
    now = datetime.now(UTC)
    payload: dict[str, object] = {
        "sub": str(uuid.uuid4()),
        "tid": str(uuid.uuid4()),
        "role": "admin",
        "typ": "access",
        "iss": "supportdesk",
        "aud": "supportdesk-api",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    payload.update(overrides)
    return {key: value for key, value in payload.items() if value is not None}


def _secret() -> str:
    return get_settings().secret_key.get_secret_value()


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(jwt.encode(_payload(), "x" * 32, algorithm="HS256"), id="wrong-secret"),
        pytest.param(jwt.encode(_payload(), None, algorithm="none"), id="alg-none"),
        pytest.param("not.a.jwt", id="garbage"),
    ],
)
def test_forged_access_tokens_are_rejected(token: str) -> None:
    with pytest.raises(InvalidTokenError) as exc_info:
        decode_access_token(token)
    assert exc_info.value.reason == "invalid"


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"typ": "refresh"}, id="wrong-type"),
        pytest.param({"aud": "someone-else"}, id="wrong-audience"),
        pytest.param({"iss": "someone-else"}, id="wrong-issuer"),
        pytest.param({"tid": None}, id="missing-tenant"),
        pytest.param({"sub": "not-a-uuid"}, id="bad-subject"),
    ],
)
def test_access_tokens_with_bad_claims_are_rejected(overrides: dict[str, object]) -> None:
    token = jwt.encode(_payload(**overrides), _secret(), algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


def test_access_token_with_edited_role_is_rejected() -> None:
    token = create_access_token(**_claims())  # type: ignore[arg-type]
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["role"] = "admin"
    forged_payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    with pytest.raises(InvalidTokenError):
        decode_access_token(f"{header}.{forged_payload}.{signature}")


def test_refresh_token_carries_tenant_and_is_stored_hashed() -> None:
    tenant_id = uuid.uuid4()
    raw = new_refresh_token(tenant_id)
    assert parse_refresh_token(raw) == tenant_id
    assert hash_refresh_token(raw) != raw
    assert len(hash_refresh_token(raw)) == 64


@pytest.mark.parametrize("raw", ["", "no-dot", "not-a-uuid.abcdefghijklmnopqrstuvwxyz0123456789"])
def test_malformed_refresh_tokens_are_rejected(raw: str) -> None:
    assert parse_refresh_token(raw) is None


def test_short_secret_key_is_rejected() -> None:
    with pytest.raises(ValidationError, match="at least 32 characters"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            database_url="postgresql+psycopg://x/y",
            redis_url="redis://x",
            celery_broker_url="redis://x",
            celery_result_backend="redis://x",
            secret_key="too-short",  # type: ignore[arg-type]
        )
