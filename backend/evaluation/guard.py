"""Runs one evaluation turn under the provider's rate limits.

A turn that hit a 429 is thrown away and asked again after the provider's ``retry-after``,
so a rate limit never becomes a wrong answer. If the provider asks for a longer wait than
the run allows, the run pauses with its progress saved.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import anyio

from evaluation.runs import RunFolder
from evaluation.throttle import RateLimitTracker, ResponseInfo, Throttle, rate_limited

MAX_RATE_LIMIT_RETRIES = 8
MAX_PROVIDER_RETRIES = 2
PROVIDER_RETRY_SECONDS = 10.0
# Waits with no retry-after header: 20 s, 40 s, 60 s...
FALLBACK_WAIT_SECONDS = 20.0


class RunPaused(Exception):
    def __init__(self, wait_seconds: float | None, reason: str) -> None:
        super().__init__(reason)
        self.wait_seconds = wait_seconds
        self.reason = reason


class ProviderRejected(Exception):
    """A non-429 4xx from the provider: a bad key, model or request. Retrying won't help."""

    def __init__(self, status: int) -> None:
        super().__init__(f"The provider rejected the request with HTTP {status}")
        self.status = status


@dataclass
class Guarded[T]:
    result: T
    responses: list[ResponseInfo]
    rate_limited: int
    provider_retries: int
    provider_failed: bool


@dataclass
class Guard:
    tracker: RateLimitTracker
    throttle: Throttle
    max_wait_seconds: float
    run: RunFolder
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep
    rate_limit_hits: int = 0

    async def turn[T](
        self,
        label: str,
        ask: Callable[[], Awaitable[T]],
        *,
        failed: Callable[[T], bool],
        requests: int,
        tokens: int,
    ) -> Guarded[T]:
        limited = retries = 0
        while True:
            await self.throttle.wait(requests, tokens, self.tracker.latest)
            mark = self.tracker.mark()
            result = await ask()
            responses = self.tracker.since(mark)
            hit = rate_limited(responses)
            if hit is not None:
                limited += 1
                self.rate_limit_hits += 1
                wait = (
                    hit.retry_after
                    if hit.retry_after is not None
                    else FALLBACK_WAIT_SECONDS * limited
                )
                self.run.event(
                    "rate_limited",
                    item=label,
                    retry_after=hit.retry_after,
                    remaining_requests=hit.remaining_requests,
                    remaining_tokens=hit.remaining_tokens,
                    wait_seconds=wait,
                )
                if wait > self.max_wait_seconds:
                    raise RunPaused(wait, f"the provider asked to wait {wait:.0f} s")
                if limited > MAX_RATE_LIMIT_RETRIES:
                    raise RunPaused(None, f"still rate limited after {limited} waits")
                await self.sleep(wait + 1)
                continue
            rejected = next((r for r in responses if 400 <= r.status < 500), None)
            if rejected is not None:
                raise ProviderRejected(rejected.status)
            if failed(result) and retries < MAX_PROVIDER_RETRIES:
                retries += 1
                statuses = [r.status for r in responses]
                self.run.event("provider_retry", item=label, statuses=statuses)
                await self.sleep(PROVIDER_RETRY_SECONDS * retries)
                continue
            return Guarded(result, responses, limited, retries, failed(result))

    def settle(self, requests: int, tokens: int) -> None:
        self.throttle.record(requests, tokens)
