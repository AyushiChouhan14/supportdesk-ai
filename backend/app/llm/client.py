"""Calls a chat provider with timeouts, retries and an optional fallback model.

Retries only happen before the first token. Once text has reached the customer, a retry
would repeat or contradict it, so a failure after that ends the reply instead.
"""

import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field

import anyio

from app.core.config import Settings
from app.core.text import strip_control_chars
from app.llm.formatting import TextCleaner
from app.llm.providers import (
    ChatMessage,
    ChatProvider,
    LlmError,
    LlmTimeoutError,
    MockProvider,
    OpenAICompatibleProvider,
    TextDelta,
    ToolCalls,
    ToolChoice,
    ToolSpec,
    Usage,
)

logger = logging.getLogger(__name__)

BACKOFF_BASE_SECONDS = 0.5
BACKOFF_MAX_SECONDS = 4.0
# A Retry-After longer than this is not waited out: the customer is told to try later.
RETRY_AFTER_CAP_SECONDS = 8.0


class LlmStreamInterruptedError(LlmError):
    """The provider failed after some text was already streamed."""

    retryable = False


@dataclass
class CallStats:
    """What one reply cost, over every model call it made (one per tool round).

    Filled in while streaming, so it's accurate even if stopped.
    """

    provider: str = ""
    model: str = ""
    attempts: int = 0
    used_fallback: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    first_token_ms: int | None = None
    latency_ms: int = 0
    prompt_chars: int = 0
    completion_chars: int = 0
    calls: int = 0
    reported_calls: int = 0
    round_usage: Usage | None = field(default=None, repr=False)
    _started: float = field(default_factory=time.monotonic, repr=False)

    @property
    def usage_reported(self) -> bool:
        """True when the provider reported usage for every completed call."""
        return self.calls > 0 and self.reported_calls == self.calls

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self._started) * 1000)

    def finish(self) -> None:
        self.latency_ms = self.elapsed_ms()
        if not self.usage_reported:
            # No usage from the provider (stopped early, or it doesn't send any): estimate
            # with the usual 4 characters per token.
            self.prompt_tokens = self.prompt_chars // 4
            self.completion_tokens = -(-self.completion_chars // 4)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


Sleep = Callable[[float], Awaitable[None]]


def backoff_delay(retry: int) -> float:
    """Full jitter: a random delay up to 0.5 s, 1 s, 2 s... capped at 4 s."""
    return random.uniform(0, min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2**retry))


class LlmClient:
    def __init__(
        self,
        primary: ChatProvider,
        fallback: ChatProvider | None = None,
        *,
        max_retries: int = 2,
        first_token_timeout: float = 20,
        idle_timeout: float = 20,
        total_timeout: float = 90,
        max_output_tokens: int = 700,
        temperature: float = 0.2,
        sleep: Sleep = anyio.sleep,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.max_retries = max_retries
        self.first_token_timeout = first_token_timeout
        self.idle_timeout = idle_timeout
        self.total_timeout = total_timeout
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature
        self._sleep = sleep

    async def aclose(self) -> None:
        for provider in (self.primary, self.fallback):
            close = getattr(provider, "aclose", None)
            if close is not None:
                await close()

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        stats: CallStats,
        *,
        tools: Sequence[ToolSpec] | None = None,
        tool_choice: ToolChoice = "auto",
    ) -> AsyncIterator[str | ToolCalls]:
        """Yields text, with citations and bold tidied by ``clean_text``, then the model's
        tool calls if it made any (only when ``tools`` are offered). Raises LlmError when
        every attempt failed before the first token, or LlmStreamInterruptedError when the
        provider failed part-way through.

        Usage adds up in ``stats`` across calls, so one CallStats can cover a whole reply.
        """
        stats.calls += 1
        stats.prompt_chars += sum(
            len(m.content) + sum(len(c.arguments) for c in m.tool_calls) for m in messages
        )
        deadline = time.monotonic() + self.total_timeout
        providers = [self.primary] + ([self.fallback] if self.fallback else [])
        last_error: LlmError | None = None
        for provider in providers:
            pending_wait: float | None = None
            for attempt in range(self.max_retries + 1):
                remaining = deadline - time.monotonic()
                if attempt:
                    delay = pending_wait if pending_wait is not None else backoff_delay(attempt - 1)
                    # A requested wait that does not fit in the remaining timeout is not taken.
                    if pending_wait is not None and pending_wait > remaining:
                        break
                    await self._sleep(min(delay, max(0.0, remaining)))
                if time.monotonic() >= deadline:
                    raise last_error or LlmTimeoutError("No time left for another attempt")
                stats.attempts += 1
                stats.provider, stats.model = provider.name, provider.model
                stats.used_fallback = provider is not self.primary
                emitted = False
                stats.round_usage = None
                attempt_stream = self._attempt(
                    provider, messages, stats, deadline, tools, tool_choice
                )
                try:
                    async for item in attempt_stream:
                        emitted = True
                        yield item
                    if stats.round_usage is not None:
                        stats.prompt_tokens += stats.round_usage.prompt_tokens
                        stats.completion_tokens += stats.round_usage.completion_tokens
                        stats.reported_calls += 1
                    return
                except LlmError as exc:
                    if emitted:
                        self._log_failure(provider, stats, exc)
                        raise LlmStreamInterruptedError(str(exc), exc.status_code) from exc
                    last_error = exc
                    self._log_failure(provider, stats, exc)
                    if not exc.retryable:
                        break
                    if exc.retry_after is not None and exc.retry_after > RETRY_AFTER_CAP_SECONDS:
                        break  # do not retry a wait longer than the cap
                    pending_wait = exc.retry_after
                finally:
                    # Closing this generator doesn't close the one it was iterating.
                    with anyio.CancelScope(shield=True):
                        await attempt_stream.aclose()
        assert last_error is not None
        raise last_error

    async def _attempt(
        self,
        provider: ChatProvider,
        messages: Sequence[ChatMessage],
        stats: CallStats,
        deadline: float,
        tools: Sequence[ToolSpec] | None,
        tool_choice: ToolChoice,
    ) -> AsyncIterator[str | ToolCalls]:
        options = {"tools": tools, "tool_choice": tool_choice} if tools else {}
        events = provider.stream(
            messages, max_tokens=self.max_output_tokens, temperature=self.temperature, **options
        ).__aiter__()
        got_text = False
        cleaner = TextCleaner()
        try:
            while True:
                limit = self.idle_timeout if got_text else self.first_token_timeout
                limit = min(limit, deadline - time.monotonic())
                if limit <= 0:
                    raise LlmTimeoutError("Reply took too long")
                # The timeout wraps only the wait for the next event, never a yield.
                try:
                    with anyio.fail_after(limit):
                        event = await events.__anext__()
                except StopAsyncIteration:
                    if rest := cleaner.flush():
                        yield rest
                    return
                except TimeoutError as exc:
                    raise LlmTimeoutError(
                        "Timed out waiting for the next token"
                        if got_text
                        else "Timed out waiting for the first token"
                    ) from exc
                if isinstance(event, Usage):
                    stats.round_usage = event
                elif isinstance(event, TextDelta):
                    if not got_text:
                        got_text = True
                        if stats.first_token_ms is None:
                            stats.first_token_ms = stats.elapsed_ms()
                    stats.completion_chars += len(event.text)
                    if text := cleaner.feed(strip_control_chars(event.text)):
                        yield text
                elif isinstance(event, ToolCalls):
                    got_text = True
                    stats.completion_chars += sum(
                        len(c.name) + len(c.arguments) for c in event.calls
                    )
                    if rest := cleaner.flush():
                        yield rest
                    yield event
        finally:
            # Closes the HTTP stream, so the provider stops generating, even when the
            # customer pressed Stop and this task is being cancelled.
            with anyio.CancelScope(shield=True):
                await events.aclose()

    @staticmethod
    def _log_failure(provider: ChatProvider, stats: CallStats, exc: LlmError) -> None:
        logger.warning(
            "llm attempt failed",
            extra={
                "provider": provider.name,
                "model": provider.model,
                "attempt": stats.attempts,
                "error_type": type(exc).__name__,
                "status_code": exc.status_code,
                "retryable": exc.retryable,
                "retry_after": exc.retry_after,
            },
        )


def build_llm_client(settings: Settings) -> LlmClient:
    if settings.llm_provider == "mock":
        primary: ChatProvider = MockProvider(settings.llm_mock_token_delay_seconds)
        fallback: ChatProvider | None = None
    else:
        assert settings.llm_base_url and settings.llm_model
        api_key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
        primary = OpenAICompatibleProvider(
            base_url=settings.llm_base_url,
            api_key=api_key,
            model=settings.llm_model,
            connect_timeout=settings.llm_connect_timeout_seconds,
            idle_timeout=settings.llm_idle_timeout_seconds,
        )
        fallback = None
        if settings.llm_fallback_model:
            fallback_url = settings.llm_fallback_base_url or settings.llm_base_url
            # Never send the primary provider's key to a different host.
            fallback_key = (
                settings.llm_fallback_api_key.get_secret_value()
                if settings.llm_fallback_api_key
                else api_key
                if fallback_url == settings.llm_base_url
                else None
            )
            fallback = OpenAICompatibleProvider(
                base_url=fallback_url,
                api_key=fallback_key,
                model=settings.llm_fallback_model,
                connect_timeout=settings.llm_connect_timeout_seconds,
                idle_timeout=settings.llm_idle_timeout_seconds,
            )
    return LlmClient(
        primary,
        fallback,
        max_retries=settings.llm_max_retries,
        first_token_timeout=settings.llm_first_token_timeout_seconds,
        idle_timeout=settings.llm_idle_timeout_seconds,
        total_timeout=settings.llm_total_timeout_seconds,
        max_output_tokens=settings.llm_max_output_tokens,
        temperature=settings.llm_temperature,
    )


_client: LlmClient | None = None


def get_llm_client(settings: Settings) -> LlmClient:
    global _client
    if _client is None:
        _client = build_llm_client(settings)
    return _client


async def close_llm_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
