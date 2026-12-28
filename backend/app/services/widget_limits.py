"""Abuse limits for widget guests, who need no account.

- Per IP: guest sessions and guest messages.
- Per store: guest messages across all IPs. Per-IP limits can be dodged with many
  addresses (or a spoofed X-Forwarded-For when no trusted proxy is set), so this caps
  what a whole botnet can make the store spend.
- A daily token budget per store for guest replies (India time days). Each message
  reserves the most a reply can cost before the model is called, atomically in Redis, and
  gives back what wasn't used afterwards, so concurrent messages can't overshoot it.

All of them fail closed: if Redis is down, guests can't chat.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import RateLimitedError, ServiceUnavailableError
from app.core.returns import STORE_TIMEZONE
from app.services.rate_limit import CHAT_RATE_LIMITED

logger = logging.getLogger(__name__)

# What a guest reply can cost beyond its output: the system prompt, up to six policy
# passages and recent history. Reserved up front, so the budget can't be overshot.
GUEST_PROMPT_TOKEN_RESERVE = 4000
BUDGET_KEY_TTL_SECONDS = 2 * 24 * 60 * 60

GUEST_CHAT_UNAVAILABLE = "Chat is temporarily unavailable"
SESSIONS_RATE_LIMITED = "Too many chats started from your network. Please try again later."
STORE_BUSY = "Chat is busy right now. Please try again in a few minutes, or sign in."
BUDGET_REACHED = (
    "Guest chat has reached today's limit. Sign in to keep chatting, or try again tomorrow."
)

# Adds ARGV[1] to the day's total unless that would pass the budget (ARGV[2]).
_RESERVE = """
local used = redis.call('incrby', KEYS[1], ARGV[1])
if used > tonumber(ARGV[2]) then
  redis.call('decrby', KEYS[1], ARGV[1])
  return -1
end
if redis.call('ttl', KEYS[1]) < 0 then
  redis.call('expire', KEYS[1], ARGV[3])
end
return used
"""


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


def budget_key(tenant_id: uuid.UUID, now: datetime) -> str:
    day = now.astimezone(STORE_TIMEZONE).date().isoformat()
    return f"widget:guest-tokens:{tenant_id}:{day}"


def _seconds_to_store_midnight(now: datetime) -> int:
    local = now.astimezone(STORE_TIMEZONE)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((midnight - local).total_seconds())


def reservation_size(settings: Settings) -> int:
    return settings.llm_max_output_tokens + GUEST_PROMPT_TOKEN_RESERVE


@dataclass
class GuestBudget:
    """Tokens reserved for one guest reply. ``settle`` records what it really used."""

    redis: Redis
    key: str
    reserved: int
    settled: bool = field(default=False)

    async def settle(self, used: int) -> None:
        if self.settled:
            return
        self.settled = True
        try:
            await self.redis.incrby(self.key, used - self.reserved)
        except RedisError as exc:
            # Keeps the full reservation counted: the budget errs on the low side.
            logger.warning(
                "could not settle guest budget", extra={"error_type": type(exc).__name__}
            )


async def reserve_guest_budget(
    redis: Redis, settings: Settings, *, tenant_id: uuid.UUID, now: datetime | None = None
) -> GuestBudget:
    now = now or datetime.now(UTC)
    amount = reservation_size(settings)
    key = budget_key(tenant_id, now)
    try:
        used = await redis.eval(  # type: ignore[misc]
            _RESERVE,
            1,
            key,
            amount,
            settings.widget_guest_daily_token_budget,
            BUDGET_KEY_TTL_SECONDS,
        )
    except RedisError as exc:
        raise _unavailable(exc) from exc
    if int(used) < 0:
        logger.info("guest budget reached", extra={"tenant_id": str(tenant_id)})
        raise RateLimitedError(_seconds_to_store_midnight(now), BUDGET_REACHED)
    return GuestBudget(redis, key, amount)
