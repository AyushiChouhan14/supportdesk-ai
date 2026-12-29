"""Chat model providers: an OpenAI-compatible HTTP client and a deterministic mock.

Providers only stream; retries, fallback and overall timeouts live in app.llm.client.
"""

import json
import logging
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, Protocol

import anyio
import httpx

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    # Raw JSON text written by the model: untrusted until validated.
    arguments: str


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True)
class ToolCalls:
    """The tool calls the model asked for, sent once its turn is complete."""

    calls: tuple[ToolCall, ...]


StreamEvent = TextDelta | Usage | ToolCalls
ToolChoice = Literal["auto", "none"]
ToolSpec = Mapping[str, Any]


class LlmError(Exception):
    """A provider call failed. ``retryable`` errors may succeed if tried again."""

    retryable = True

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class LlmTimeoutError(LlmError):
    pass


class LlmRequestError(LlmError):
    """The provider rejected the request (bad key, unknown model, bad input)."""

    retryable = False


class ChatProvider(Protocol):
    name: str
    model: str

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
        tools: Sequence[ToolSpec] | None = None,
        tool_choice: ToolChoice = "auto",
    ) -> AsyncIterator[StreamEvent]: ...


def parse_retry_after(value: str | None) -> float | None:
    """Seconds to wait from a Retry-After header (delta seconds or an HTTP date)."""
    if not value:
        return None
    raw = value.strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _error_for_status(status_code: int, headers: Mapping[str, str] | None = None) -> LlmError:
    retry_after = None
    if headers is not None and (status_code == 429 or status_code >= 500):
        retry_after = parse_retry_after(headers.get("retry-after"))
    if status_code == 429 or status_code >= 500:
        return LlmError(f"Provider returned {status_code}", status_code, retry_after)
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
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
        tools: Sequence[ToolSpec] | None = None,
        tool_choice: ToolChoice = "auto",
    ) -> AsyncIterator[StreamEvent]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [_wire_message(m) for m in messages],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = tool_choice
        calls = _ToolCallBuffer()
        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise _error_for_status(response.status_code, response.headers)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    for event in _parse_chunk(data, calls):
                        yield event
        except httpx.TimeoutException as exc:
            raise LlmTimeoutError("Provider timed out") from exc
        except httpx.TransportError as exc:
            raise LlmError(f"Could not reach the provider ({type(exc).__name__})") from exc
        if calls.parts:
            yield ToolCalls(calls.finish())


def _wire_message(message: ChatMessage) -> dict[str, Any]:
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        wire["content"] = message.content or None
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        wire["tool_call_id"] = message.tool_call_id
    return wire


class _ToolCallBuffer:
    """Tool calls arrive in pieces keyed by index: id and name first, then the arguments."""

    MAX_CALLS = 16
    MAX_ARGUMENT_CHARS = 8000

    def __init__(self) -> None:
        self.parts: dict[int, dict[str, str]] = {}

    def add(self, delta: object) -> None:
        if not isinstance(delta, dict):
            raise LlmError("Provider sent a malformed tool call")
        index = delta.get("index", 0)
        if not isinstance(index, int) or not 0 <= index < self.MAX_CALLS:
            raise LlmError("Provider sent too many tool calls")
        part = self.parts.setdefault(index, {"id": "", "name": "", "arguments": ""})
        function = delta.get("function") or {}
        if isinstance(delta.get("id"), str):
            part["id"] = delta["id"]
        if isinstance(function.get("name"), str):
            part["name"] += function["name"]
        if isinstance(function.get("arguments"), str):
            part["arguments"] += function["arguments"]
        if len(part["arguments"]) > self.MAX_ARGUMENT_CHARS:
            raise LlmError("Provider sent oversized tool arguments")

    def finish(self) -> tuple[ToolCall, ...]:
        return tuple(
            ToolCall(
                id=part["id"] or f"call_{index}", name=part["name"], arguments=part["arguments"]
            )
            for index, part in sorted(self.parts.items())
        )


def _parse_chunk(data: str, calls: _ToolCallBuffer) -> list[StreamEvent]:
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
        delta = choice.get("delta") or {}
        content = delta.get("content")
        if isinstance(content, str) and content:
            events.append(TextDelta(content))
        for call_delta in delta.get("tool_calls") or []:
            calls.add(call_delta)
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


_SUGGESTION_PROMPT = "You draft replies for a human support agent"
_MOCK_SUGGESTIONS = {
    "en": (
        "Hi, thanks for your patience. I'm from the support team and I'm looking into this "
        "for you now. I'll update you here as soon as I can."
    ),
    "hinglish": (
        "Hi, aapke patience ke liye thanks. Main support team se hoon aur abhi aapka issue "
        "dekh raha hoon. Jaise hi update milega, main yahin bataunga."
    ),
    "hi": (
        "नमस्ते, धैर्य रखने के लिए धन्यवाद। मैं सपोर्ट टीम से हूँ और अभी आपका मामला देख रहा हूँ। "
        "जैसे ही कोई अपडेट होगा, मैं यहीं बताऊँगा।"
    ),
}

_ORDER_NUMBER = re.compile(r"\b[A-Za-z]{2,5}-\d{3,8}\b")
_RECENT_LOOKUPS = re.compile(r"<recent_lookups>(.*?)</recent_lookups>", re.DOTALL)
_CUSTOMER_MESSAGE = re.compile(r"<customer_message>\n?(.*?)\n?</customer_message>", re.DOTALL)
_RETURN_WORDS = re.compile(r"return|exchange|wapas|wapis|vapas|badal|लौटा|वापस|बदल", re.I)
_EXCHANGE_WORDS = re.compile(r"exchange|badal|बदल", re.I)
# "I want to return ...", "please exchange ...", "wapas karna hai": going ahead, not asking.
_GO_AHEAD_WORDS = re.compile(
    r"\b(?:i\s+want|i'd\s+like|i\s+would\s+like|please|go\s+ahead|karna\s+hai|"
    r"karni\s+hai|karwana|chahta|chahti)\b|करना\s+है",
    re.I,
)
_ITEM_NUMBER = re.compile(r"\bitem\s*#?\s*(\d{1,2})\b", re.I)
_NEW_SIZE = re.compile(r"\bsize\s+([A-Za-z0-9]{1,4})\b", re.I)


def _mock_proposal(question: str, order_number: str) -> dict[str, object] | None:
    if not _GO_AHEAD_WORDS.search(question):
        return None
    item = _ITEM_NUMBER.search(question)
    if item is None:
        return None
    arguments: dict[str, object] = {
        "order_number": order_number.upper(),
        "item_number": int(item.group(1)),
        "request": "return",
    }
    if _EXCHANGE_WORDS.search(question):
        size = _NEW_SIZE.search(question)
        if size is None:
            return None
        arguments |= {"request": "exchange", "new_size": size.group(1).upper()}
    return arguments


def _mock_tool_call(messages: Sequence[ChatMessage]) -> ToolCall:
    """Picks one tool from the latest question: a proposal when the customer says they
    want to return or exchange a numbered item, eligibility or status for a known order
    (named in the question or looked up earlier), otherwise the order list."""
    prompt = messages[-1].content
    asked = _CUSTOMER_MESSAGE.findall(prompt)
    question = asked[-1] if asked else prompt
    named = _ORDER_NUMBER.findall(question)
    lookups = _RECENT_LOOKUPS.search(prompt)
    earlier = _ORDER_NUMBER.findall(lookups.group(1)) if lookups else []
    order_number = (named or earlier[-1:] or [None])[0]
    proposal = (
        _mock_proposal(question, order_number)
        if order_number and _RETURN_WORDS.search(question)
        else None
    )
    if proposal is not None:
        name, arguments = "propose_return_or_exchange", proposal
    elif order_number and _RETURN_WORDS.search(question):
        name, arguments = "check_return_eligibility", {"order_number": order_number.upper()}
    elif order_number:
        name, arguments = "get_order_status", {"order_number": order_number.upper()}
    else:
        name, arguments = "list_my_orders", {}
    return ToolCall(id="mock_call_1", name=name, arguments=json.dumps(arguments))


def _mock_tool_summary(results: Sequence[str]) -> str:
    """One plain sentence per tool result, so offline runs show what the tools found."""
    sentences: list[str] = []
    for raw in results:
        try:
            result = json.loads(raw)
        except ValueError:
            continue
        if "orders" in result:
            orders = result["orders"][:3]
            listed = ", ".join(f"{o['order_number']} ({o['status']})" for o in orders)
            sentences.append(f"Your recent orders: {listed}." if orders else "You have no orders.")
        elif "order" in result:
            order = result["order"]
            sentences.append(f"Order {order['order_number']} is {order['status_label']}.")
        elif "results" in result:
            for item in result["results"]:
                verdict = "can be" if item["eligible"] else "can't be"
                sentences.append(
                    f"Item {item['item_number']} ({item['name']}) {verdict} "
                    f"{result['request']}ed: {item['explanation']}"
                )
        elif "proposed" in result:
            label = f"item {result['item_number']} ({result['name']})"
            if result["proposed"]:
                sentences.append(
                    f"I can set up a {result['request']} for {label}. Check the details and "
                    "press Confirm to send it; a support agent will then review it."
                )
            else:
                sentences.append(
                    f"I can't set up a {result['request']} for {label}: {result['explanation']}"
                )
        elif "error" in result:
            sentences.append(result.get("detail") or "I couldn't look that up.")
    return " ".join(sentences) or "I couldn't look that up."


class MockProvider:
    """Deterministic stand-in for local runs and tests; refused in production.

    It doesn't understand the question. It quotes the first sentences of the first source
    in the prompt and cites it, or replies NO_ANSWER when there are no sources, so the
    whole chat flow (streaming, citations, weak evidence) works without an API key.
    With tools it calls one tool chosen by keywords, then summarises the result. Asked
    for a ticket's suggested reply, it writes a fixed holding reply in the right language.
    """

    name = "mock"
    model = "mock"

    def __init__(self, token_delay_seconds: float = 0.0) -> None:
        self.token_delay_seconds = token_delay_seconds

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
        tools: Sequence[ToolSpec] | None = None,
        tool_choice: ToolChoice = "auto",
    ) -> AsyncIterator[StreamEvent]:
        from app.llm.prompts import NO_ANSWER, unescape

        system = messages[0].content if messages else ""
        prompt = messages[-1].content if messages else ""
        language = _LANGUAGE.search(system)
        sources = _SOURCE.findall(prompt)
        asked_at = max((i for i, m in enumerate(messages) if m.role == "user"), default=-1)
        tool_results = [m.content for m in messages[asked_at + 1 :] if m.role == "tool"]
        if tools and tool_choice == "auto" and not tool_results:
            prompt_tokens = sum(len(m.content) for m in messages) // 4
            yield Usage(prompt_tokens=prompt_tokens, completion_tokens=8)
            yield ToolCalls((_mock_tool_call(messages),))
            return
        if system.startswith(_SUGGESTION_PROMPT):
            code = language.group(1) if language else "en"
            reply = _MOCK_SUGGESTIONS.get(code, _MOCK_SUGGESTIONS["en"])
        elif tools:
            reply = _mock_tool_summary(tool_results)
        elif sources:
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
