"""Staying under the provider's rate limits.

``RateLimitTracker`` wraps the HTTP transport of the real provider client, so it sees every
response's status and rate-limit headers (Groq: ``retry-after`` and ``x-ratelimit-*``)
without the app code changing. It never reads or keeps request headers, so the API key
stays where it is.

``Throttle`` waits *before* a question starts until the rolling one-minute window has room
for it, so the wait never counts as reply latency.
"""

import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import anyio
import httpx

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]

_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


def parse_duration(value: str | None) -> float | None:
    """Seconds from "2", "7.66s", "2m59.56s", "1h2m3s" or "120ms"; None if unreadable."""
    if value is None:
        return None
    value = value.strip()
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    parts = _DURATION_PART.findall(value)
    if not parts or "".join(n + u for n, u in parts) != value:
        return None
    scale = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
    return sum(float(number) * scale[unit] for number, unit in parts)


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


@dataclass(frozen=True)
class ResponseInfo:
    at: float
    status: int
    retry_after: float | None = None
    # Groq: requests-per-day and tokens-per-minute budgets.
    limit_requests: int | None = None
    remaining_requests: int | None = None
    reset_requests: float | None = None
    limit_tokens: int | None = None
    remaining_tokens: int | None = None
    reset_tokens: float | None = None

    @classmethod
    def from_response(cls, response: httpx.Response, at: float) -> "ResponseInfo":
        h = response.headers
        return cls(
            at=at,
            status=response.status_code,
            retry_after=parse_duration(h.get("retry-after")),
            limit_requests=_int(h.get("x-ratelimit-limit-requests")),
            remaining_requests=_int(h.get("x-ratelimit-remaining-requests")),
            reset_requests=parse_duration(h.get("x-ratelimit-reset-requests")),
            limit_tokens=_int(h.get("x-ratelimit-limit-tokens")),
            remaining_tokens=_int(h.get("x-ratelimit-remaining-tokens")),
            reset_tokens=parse_duration(h.get("x-ratelimit-reset-tokens")),
        )


class RateLimitTracker(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, clock: Clock = time.monotonic) -> None:
        self.inner = inner
        self.clock = clock
        self.responses: list[ResponseInfo] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        self.responses.append(ResponseInfo.from_response(response, self.clock()))
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()

    def mark(self) -> int:
        return len(self.responses)

    def since(self, mark: int) -> list[ResponseInfo]:
        return self.responses[mark:]

    @property
    def latest(self) -> ResponseInfo | None:
        return self.responses[-1] if self.responses else None


def rate_limited(responses: list[ResponseInfo]) -> ResponseInfo | None:
    return next((r for r in responses if r.status == 429), None)


@dataclass
class Throttle:
    """Rolling one-minute budget of requests and tokens, plus the provider's own view."""

    requests_per_minute: int
    tokens_per_minute: int
    clock: Clock = time.monotonic
    sleep: Sleep = anyio.sleep
    window: deque[tuple[float, int]] = field(default_factory=deque)
    waited_seconds: float = 0.0

    def record(self, requests: int, tokens: int) -> None:
        """What a finished question used, spread over its requests."""
        now = self.clock()
        for _ in range(requests):
            self.window.append((now, tokens // max(requests, 1)))

    def _trim(self, now: float) -> None:
        while self.window and now - self.window[0][0] >= 60:
            self.window.popleft()

    def delay_for(self, requests: int, tokens: int, latest: ResponseInfo | None) -> float:
        """Seconds to wait before a question expected to make ``requests`` calls using
        ``tokens`` tokens in total."""
        now = self.clock()
        self._trim(now)
        delay = 0.0
        # Requests: the oldest ones must leave the window first.
        excess = len(self.window) + requests - self.requests_per_minute
        if excess > 0 and self.window:
            index = min(excess, len(self.window)) - 1
            delay = max(delay, 60 - (now - self.window[index][0]))
        # Tokens: drop the oldest entries until the rest plus this question fit.
        used = sum(t for _, t in self.window)
        budget = min(tokens, self.tokens_per_minute)
        for at, spent in self.window:
            if used + budget <= self.tokens_per_minute:
                break
            used -= spent
            delay = max(delay, 60 - (now - at))
        # The provider's own count is the truth when it's lower than ours.
        if latest is not None and latest.remaining_tokens is not None:
            elapsed = now - latest.at
            reset = (latest.reset_tokens or 0) - elapsed
            if latest.remaining_tokens < budget and reset > 0:
                delay = max(delay, reset)
        return max(delay, 0.0)

    async def wait(self, requests: int, tokens: int, latest: ResponseInfo | None) -> float:
        delay = self.delay_for(requests, tokens, latest)
        if delay > 0:
            self.waited_seconds += delay
            await self.sleep(delay)
        return delay
