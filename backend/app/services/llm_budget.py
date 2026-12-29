"""Daily LLM token budgets, so nobody (a demo visitor or an abuser) can run up the bill.

Three counters, each per India-time day, and every call checks all that apply:
- the whole service (LLM_DAILY_TOKEN_BUDGET), which protects the provider account,
- each store (LLM_DAILY_TOKEN_BUDGET_PER_STORE),
- each store's widget guests (WIDGET_GUEST_DAILY_TOKEN_BUDGET), counted inside the store's.

A call reserves the most it can cost before the model is called, on all its counters in
one atomic Redis script (all or none), and gives back what it didn't use afterwards, so
concurrent calls can't overshoot. A reply whose tool calls cost more than the reservation
is still counted in full, so the budget can be passed by at most that difference.

Fails closed: if Redis is down, no LLM call is made.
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

logger = logging.getLogger(__name__)

# What a reply can cost beyond its output: the system prompt, up to six policy passages
# and recent history.
PROMPT_TOKEN_RESERVE = 4000
BUDGET_KEY_TTL_SECONDS = 2 * 24 * 60 * 60

ASSISTANT_UNAVAILABLE = "The assistant is temporarily unavailable"
DAILY_LIMIT_REACHED = (
    "The assistant has reached today's limit. Please try again tomorrow, "
    "or raise a ticket and a person will reply."
)
GUEST_LIMIT_REACHED = (
    "Guest chat has reached today's limit. Sign in to keep chatting, or try again tomorrow."
)

# Adds ARGV[1] to every key unless that would pass its limit (ARGV[3], ARGV[4]...). Returns
# 0, or the 1-based index of the first key that would go over (nothing is added then).
_RESERVE = """
for i, key in ipairs(KEYS) do
  local used = redis.call('incrby', key, ARGV[1])
  if used > tonumber(ARGV[i + 2]) then
    for j = 1, i do
      redis.call('decrby', KEYS[j], ARGV[1])
    end
    return i
  end
  if redis.call('ttl', key) < 0 then
    redis.call('expire', key, ARGV[2])
  end
end
return 0
"""


def store_day(now: datetime) -> str:
    return now.astimezone(STORE_TIMEZONE).date().isoformat()


def global_key(now: datetime) -> str:
    return f"llm:tokens:all:{store_day(now)}"


def store_key(tenant_id: uuid.UUID, now: datetime) -> str:
    return f"llm:tokens:store:{tenant_id}:{store_day(now)}"


def guest_key(tenant_id: uuid.UUID, now: datetime) -> str:
    return f"widget:guest-tokens:{tenant_id}:{store_day(now)}"


def seconds_to_store_midnight(now: datetime) -> int:
    local = now.astimezone(STORE_TIMEZONE)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((midnight - local).total_seconds())


def reservation_size(settings: Settings) -> int:
    return settings.llm_max_output_tokens + PROMPT_TOKEN_RESERVE


@dataclass
class TokenReservation:
    """Tokens held for one LLM call. ``settle`` records what it really used."""

    redis: Redis | None
    keys: tuple[str, ...]
    reserved: int
    settled: bool = field(default=False)

    async def settle(self, used: int) -> None:
        if self.settled:
            return
        self.settled = True
        if self.redis is None or not self.keys:
            return
        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                for key in self.keys:
                    pipe.incrby(key, used - self.reserved)
                await pipe.execute()
        except RedisError as exc:
            # Keeps the full reservation counted: the budget errs on the low side.
            logger.warning(
                "could not settle token budget", extra={"error_type": type(exc).__name__}
            )


async def reserve(
    redis: Redis,
    settings: Settings,
    *,
    tenant_id: uuid.UUID,
    guest: bool = False,
    now: datetime | None = None,
) -> TokenReservation:
    """Raises RateLimitedError (until India midnight) if any budget that applies is spent."""
    now = now or datetime.now(UTC)
    amount = reservation_size(settings)
    limits: list[tuple[str, int, str]] = []
    if settings.llm_daily_token_budget is not None:
        limits.append((global_key(now), settings.llm_daily_token_budget, DAILY_LIMIT_REACHED))
    if settings.llm_daily_token_budget_per_store is not None:
        limits.append(
            (
                store_key(tenant_id, now),
                settings.llm_daily_token_budget_per_store,
                DAILY_LIMIT_REACHED,
            )
        )
    if guest:
        limits.append(
            (
                guest_key(tenant_id, now),
                settings.widget_guest_daily_token_budget,
                GUEST_LIMIT_REACHED,
            )
        )
    if not limits:
        return TokenReservation(None, (), amount)

    keys = tuple(key for key, _, _ in limits)
    try:
        over = await redis.eval(  # type: ignore[misc]
            _RESERVE,
            len(keys),
            *keys,
            amount,
            BUDGET_KEY_TTL_SECONDS,
            *(limit for _, limit, _ in limits),
        )
    except RedisError as exc:
        logger.error("token budget unavailable", extra={"error_type": type(exc).__name__})
        raise ServiceUnavailableError(ASSISTANT_UNAVAILABLE) from exc
    if int(over):
        key, _, message = limits[int(over) - 1]
        logger.info(
            "token budget reached",
            extra={"tenant_id": str(tenant_id), "budget": key.rsplit(":", 1)[0]},
        )
        raise RateLimitedError(seconds_to_store_midnight(now), message)
    return TokenReservation(redis, keys, amount)
