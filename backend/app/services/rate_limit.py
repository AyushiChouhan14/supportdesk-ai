import hashlib
import logging
import uuid

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import RateLimitedError, ServiceUnavailableError

logger = logging.getLogger(__name__)


def _account_key(tenant_slug: str, email: str) -> str:
    digest = hashlib.sha256(f"{tenant_slug}\x00{email.lower()}".encode()).hexdigest()
    return f"rl:login:account:{digest}"


def _ip_key(client_ip: str) -> str:
    return f"rl:login:ip:{client_ip}"


async def _increment(redis: Redis, key: str, window: int) -> tuple[int, int]:
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window, nx=True)
        pipe.ttl(key)
        count, _, ttl = await pipe.execute()
    return int(count), int(ttl)


def _unavailable(exc: Exception) -> ServiceUnavailableError:
    logger.error("rate limiter unavailable", extra={"error_type": type(exc).__name__})
    return ServiceUnavailableError("Sign-in is temporarily unavailable")


async def check_login_allowed(
    redis: Redis, settings: Settings, *, client_ip: str, tenant_slug: str, email: str
) -> None:
    """Counts every attempt per IP and blocks accounts with too many recent failures.

    Fails closed: if Redis is unreachable nobody can log in, rather than allowing
    unlimited password guessing.
    """
    try:
        ip_count, ip_ttl = await _increment(
            redis, _ip_key(client_ip), settings.login_window_seconds
        )
        if ip_count > settings.login_ip_max_attempts:
            raise RateLimitedError(ip_ttl)

        account_key = _account_key(tenant_slug, email)
        failures = await redis.get(account_key)
        if failures is not None and int(failures) >= settings.login_max_failures:
            raise RateLimitedError(await redis.ttl(account_key))
    except RedisError as exc:
        raise _unavailable(exc) from exc


async def record_login_failure(
    redis: Redis, settings: Settings, *, tenant_slug: str, email: str
) -> None:
    try:
        await _increment(redis, _account_key(tenant_slug, email), settings.login_window_seconds)
    except RedisError as exc:
        raise _unavailable(exc) from exc


async def clear_login_failures(redis: Redis, *, tenant_slug: str, email: str) -> None:
    try:
        await redis.delete(_account_key(tenant_slug, email))
    except RedisError as exc:
        raise _unavailable(exc) from exc


API_RATE_LIMITED = "Too many requests from your network. Please wait a minute."
API_WINDOW_SECONDS = 60


async def check_api_request_allowed(redis: Redis, settings: Settings, *, client_ip: str) -> None:
    """A ceiling on all requests from one address. Fails open: an outage of the limiter
    shouldn't take the site down, and the limits that guard sign-in and LLM spend fail
    closed on their own."""
    limit = settings.api_requests_per_ip_per_minute
    if limit == 0:
        return
    try:
        count, ttl = await _increment(redis, f"rl:api:ip:{client_ip}", API_WINDOW_SECONDS)
    except RedisError as exc:
        logger.warning("api rate limiter unavailable", extra={"error_type": type(exc).__name__})
        return
    if count > limit:
        raise RateLimitedError(ttl, API_RATE_LIMITED)


CHAT_RATE_LIMITED = "You're sending messages too quickly. Please wait a moment."


async def check_chat_allowed(
    redis: Redis, settings: Settings, *, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """Caps replies per customer, which caps LLM spend. Fails closed, like login."""
    try:
        count, ttl = await _increment(
            redis, f"rl:chat:{tenant_id}:{user_id}", settings.chat_window_seconds
        )
    except RedisError as exc:
        logger.error("rate limiter unavailable", extra={"error_type": type(exc).__name__})
        raise ServiceUnavailableError("Chat is temporarily unavailable") from exc
    if count > settings.chat_max_messages_per_window:
        raise RateLimitedError(ttl, CHAT_RATE_LIMITED)
