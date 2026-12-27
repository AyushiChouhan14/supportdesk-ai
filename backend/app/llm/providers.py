"""Chat model providers: an OpenAI-compatible HTTP client and a deterministic mock.

Providers only stream; retries, fallback and overall timeouts live in app.llm.client.
"""

import json
import logging
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

import anyio
import httpx

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int


StreamEvent = TextDelta | Usage


class LlmError(Exception):
    """A provider call failed. ``retryable`` errors may succeed if tried again."""

    retryable = True

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LlmTimeoutError(LlmError):
    pass


class LlmRequestError(LlmError):
    """The provider rejected the request (bad key, unknown model, bad input)."""

    retryable = False


class ChatProvider(Protocol):
    name: str
    model: str

    def stream(
        self, messages: Sequence[ChatMessage], *, max_tokens: int, temperature: float
    ) -> AsyncIterator[StreamEvent]: ...


def _error_for_status(status_code: int) -> LlmError:
    if status_code == 429 or status_code >= 500:
        return LlmError(f"Provider returned {status_code}", status_code)
    return LlmRequestError(f"Provider rejected the request with {status_code}", status_code)


class OpenAICompatibleProvider:
    """Streams from any server implementing POST {base_url}/chat/completions.

    The read timeout bounds the gap between streamed chunks; the caller bounds the wait
    for the first token and the whole reply.
    """

    name = "openai"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        model: str,
        connect_timeout: float,
        idle_timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(connect=connect_timeout, read=idle_timeout, write=10, pool=5),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def stream(
        self, messages: Sequence[ChatMessage], *, max_tokens: int, temperature: float
    ) -> AsyncIterator[StreamEvent]:
        payload = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise _error_for_status(response.status_code)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    for event in _parse_chunk(data):
                        yield event
        except httpx.TimeoutException as exc:
            raise LlmTimeoutError("Provider timed out") from exc
        except httpx.TransportError as exc:
            raise LlmError(f"Could not reach the provider ({type(exc).__name__})") from exc


def _parse_chunk(data: str) -> list[StreamEvent]:
    try:
        chunk = json.loads(data)
    except ValueError as exc:
        raise LlmError("Provider sent a malformed stream chunk") from exc
    if not isinstance(chunk, dict):
        raise LlmError("Provider sent a malformed stream chunk")
    if chunk.get("error"):
        raise LlmError("Provider reported an error mid-stream")
    events: list[StreamEvent] = []
    for choice in chunk.get("choices") or []:
        content = (choice.get("delta") or {}).get("content")
        if isinstance(content, str) and content:
            events.append(TextDelta(content))
    usage = chunk.get("usage")
    if isinstance(usage, dict):
        events.append(
            Usage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
            )
        )
    return events


_SOURCE = re.compile(r'<source id="(\d+)"[^>]*>\n?(.*?)\n?</source>', re.DOTALL)
_LANGUAGE = re.compile(r"^Reply language: (\w+)$", re.MULTILINE)
_FIRST_SENTENCES = re.compile(r"(.+?[.!?।])(\s|$)", re.DOTALL)

_MOCK_LEADS = {
    "en": "Here's what our policy says:",
    "hinglish": "Policy ke hisaab se:",
    "hi": "हमारी नीति के अनुसार:",
}


class MockProvider:
    """Deterministic stand-in for local runs and tests; refused in production.

    It doesn't understand the question. It quotes the first sentences of the first source
    in the prompt and cites it, or replies NO_ANSWER when there are no sources, so the
    whole chat flow (streaming, citations, weak evidence) works without an API key.
    """

    name = "mock"
    model = "mock"

    def __init__(self, token_delay_seconds: float = 0.0) -> None:
        self.token_delay_seconds = token_delay_seconds

    async def stream(
        self, messages: Sequence[ChatMessage], *, max_tokens: int, temperature: float
    ) -> AsyncIterator[StreamEvent]:
        from app.llm.prompts import NO_ANSWER, unescape

        system = messages[0].content if messages else ""
        prompt = messages[-1].content if messages else ""
        language = _LANGUAGE.search(system)
        sources = _SOURCE.findall(prompt)
        if sources:
            number, body = sources[0]
            body = unescape(body)
            # Drop the "Policy > Section" line the chunker puts first.
            lines = body.splitlines()
            text = " ".join(lines[1:] if len(lines) > 1 else lines)
            match = _FIRST_SENTENCES.match(text.strip())
            excerpt = match.group(1) if match else text.strip()[:300]
            lead = _MOCK_LEADS.get(language.group(1) if language else "en", _MOCK_LEADS["en"])
            reply = f"{lead} {excerpt} [{number}]"
        else:
            reply = NO_ANSWER
        words = re.findall(r"\S+\s*", reply)[:max_tokens]
        for word in words:
            if self.token_delay_seconds:
                await anyio.sleep(self.token_delay_seconds)
            yield TextDelta(word)
        prompt_chars = sum(len(m.content) for m in messages)
        yield Usage(prompt_tokens=prompt_chars // 4, completion_tokens=len(words))
