"""Abuse limits for widget guests, who need no account.

- Per IP: guest sessions and guest messages.
- Per store: guest messages across all IPs. Per-IP limits can be dodged with many
  addresses (or a spoofed X-Forwarded-For when no trusted proxy is set), so this caps
  what a whole botnet can make the store spend.
- A daily token budget per store for guest replies, on top of the service-wide and
  per-store budgets every LLM call is held to (app/services/llm_budget.py).

All of them fail closed: if Redis is down, guests can't chat.
"""

import logging
import uuid
from datetime import datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import RateLimitedError, ServiceUnavailableError
from app.services import llm_budget
from app.services.llm_budget import guest_key as budget_key
from app.services.llm_budget import reservation_size
from app.services.rate_limit import CHAT_RATE_LIMITED

__all__ = ["BUDGET_REACHED", "budget_key", "reservation_size", "reserve_guest_budget"]

logger = logging.getLogger(__name__)

GUEST_CHAT_UNAVAILABLE = "Chat is temporarily unavailable"
SESSIONS_RATE_LIMITED = "Too many chats started from your network. Please try again later."
STORE_BUSY = "Chat is busy right now. Please try again in a few minutes, or sign in."
BUDGET_REACHED = llm_budget.GUEST_LIMIT_REACHED


def _unavailable(exc: Exception) -> ServiceUnavailableError:
    logger.error("widget limiter unavailable", extra={"error_type": type(exc).__name__})
    return ServiceUnavailableError(GUEST_CHAT_UNAVAILABLE)


async def _count(redis: Redis, key: str, window: int) -> tuple[int, int]:
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window, nx=True)
        pipe.ttl(key)
        count, _, ttl = await pipe.execute()
    return int(count), int(ttl)


async def check_session_allowed(redis: Redis, settings: Settings, *, client_ip: str) -> None:
    try:
        count, ttl = await _count(
            redis, f"rl:widget:sessions:ip:{client_ip}", settings.widget_session_window_seconds
        )
    except RedisError as exc:
        raise _unavailable(exc) from exc
    if count > settings.widget_sessions_per_ip:
        raise RateLimitedError(ttl, SESSIONS_RATE_LIMITED)


async def check_guest_message_allowed(
    redis: Redis, settings: Settings, *, tenant_id: uuid.UUID, client_ip: str
) -> None:
    """The IP's count goes up first, so one noisy address doesn't use up the store's."""
    window = settings.widget_guest_window_seconds
    try:
        count, ttl = await _count(redis, f"rl:widget:messages:ip:{client_ip}", window)
        if count > settings.widget_guest_messages_per_ip:
            raise RateLimitedError(ttl, CHAT_RATE_LIMITED)
        count, ttl = await _count(redis, f"rl:widget:messages:tenant:{tenant_id}", window)
        if count > settings.widget_guest_messages_per_tenant:
            raise RateLimitedError(ttl, STORE_BUSY)
    except RedisError as exc:
        raise _unavailable(exc) from exc


async def reserve_guest_budget(
    redis: Redis, settings: Settings, *, tenant_id: uuid.UUID, now: datetime | None = None
) -> llm_budget.TokenReservation:
    try:
        return await llm_budget.reserve(redis, settings, tenant_id=tenant_id, guest=True, now=now)
    except ServiceUnavailableError as exc:
        raise ServiceUnavailableError(GUEST_CHAT_UNAVAILABLE) from exc
