import asyncio
import hashlib
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import get_settings
from app.core.widget import GUEST_TOKEN_TYPE

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "supportdesk"
JWT_AUDIENCE = "supportdesk-api"
ACCESS_TOKEN_TYPE = "access"

_password_hasher = PasswordHasher()
_DUMMY_HASH = _password_hasher.hash("timing-equaliser-not-a-real-password")
_password_slots: asyncio.Semaphore | None = None
_password_loop: asyncio.AbstractEventLoop | None = None


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def verify_dummy_password(password: str) -> None:
    """Spend the same time as a real check so unknown users can't be detected by timing."""
    verify_password(password, _DUMMY_HASH)


def reset_password_hash_slots() -> None:
    """Drop the cached semaphore. Tests use this after changing the concurrency limit."""
    global _password_slots, _password_loop
    _password_slots = None
    _password_loop = None


def _password_semaphore() -> asyncio.Semaphore:
    global _password_slots, _password_loop
    loop = asyncio.get_running_loop()
    if _password_slots is None or _password_loop is not loop:
        _password_slots = asyncio.Semaphore(get_settings().password_hash_max_concurrency)
        _password_loop = loop
    return _password_slots


async def _run_password_job[T](fn: Callable[..., T], *args: object) -> T:
    """Argon2 must not run on the event loop: one hash would stall every other request."""
    async with _password_semaphore():
        return await asyncio.to_thread(fn, *args)


async def hash_password_async(password: str) -> str:
    return await _run_password_job(hash_password, password)


async def verify_password_async(password: str, password_hash: str) -> bool:
    return await _run_password_job(verify_password, password, password_hash)


async def verify_dummy_password_async(password: str) -> None:
    await _run_password_job(verify_dummy_password, password)


def password_needs_rehash(password_hash: str) -> bool:
    return _password_hasher.check_needs_rehash(password_hash)


class InvalidTokenError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str


def create_access_token(
    *, user_id: uuid.UUID, tenant_id: uuid.UUID, role: str, now: datetime | None = None
) -> str:
    settings = get_settings()
    issued_at = now or datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "tid": str(tenant_id),
        "role": role,
        "typ": ACCESS_TOKEN_TYPE,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": issued_at,
        "exp": issued_at + timedelta(seconds=settings.access_token_ttl_seconds),
    }
    return jwt.encode(payload, settings.secret_key.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> AccessTokenClaims:
    try:
        payload = jwt.decode(
            token,
            get_settings().secret_key.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            audience=JWT_AUDIENCE,
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "tid", "typ", "role"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise InvalidTokenError("expired") from exc
    except jwt.PyJWTError as exc:
        raise InvalidTokenError("invalid") from exc

    if payload.get("typ") != ACCESS_TOKEN_TYPE:
        raise InvalidTokenError("invalid")
    try:
        return AccessTokenClaims(
            user_id=uuid.UUID(payload["sub"]),
            tenant_id=uuid.UUID(payload["tid"]),
            role=str(payload["role"]),
        )
    except (ValueError, TypeError) as exc:
        raise InvalidTokenError("invalid") from exc


@dataclass(frozen=True)
class GuestClaims:
    """A widget visitor who isn't signed in. The store comes from the widget key the
    session was issued for; the guest id is random and owns the guest's conversations."""

    guest_id: uuid.UUID
    tenant_id: uuid.UUID


def create_guest_token(
    *, guest_id: uuid.UUID, tenant_id: uuid.UUID, now: datetime | None = None
) -> str:
    settings = get_settings()
    issued_at = now or datetime.now(UTC)
    payload = {
        "sub": str(guest_id),
        "tid": str(tenant_id),
        "typ": GUEST_TOKEN_TYPE,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": issued_at,
        "exp": issued_at + timedelta(seconds=settings.widget_session_ttl_seconds),
    }
    return jwt.encode(payload, settings.secret_key.get_secret_value(), algorithm=JWT_ALGORITHM)


def decode_guest_token(token: str) -> GuestClaims:
    """Only guest tokens: an access token (or anything else) is refused, and the access
    token decoder refuses guest tokens in turn."""
    try:
        payload = jwt.decode(
            token,
            get_settings().secret_key.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            audience=JWT_AUDIENCE,
            issuer=JWT_ISSUER,
            options={"require": ["exp", "iat", "sub", "tid", "typ"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise InvalidTokenError("expired") from exc
    except jwt.PyJWTError as exc:
        raise InvalidTokenError("invalid") from exc
    if payload.get("typ") != GUEST_TOKEN_TYPE or "role" in payload:
        raise InvalidTokenError("invalid")
    try:
        return GuestClaims(guest_id=uuid.UUID(payload["sub"]), tenant_id=uuid.UUID(payload["tid"]))
    except (ValueError, TypeError) as exc:
        raise InvalidTokenError("invalid") from exc


def new_refresh_token(tenant_id: uuid.UUID) -> str:
    """Opaque refresh token. The tenant prefix lets lookups filter by tenant_id."""
    return f"{tenant_id}.{secrets.token_urlsafe(32)}"


def parse_refresh_token(raw: str) -> uuid.UUID | None:
    tenant_part, separator, secret_part = raw.partition(".")
    if not separator or len(secret_part) < 32:
        return None
    try:
        return uuid.UUID(tenant_part)
    except ValueError:
        return None


def hash_refresh_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
