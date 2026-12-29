"""Chat streams send a comment line while quiet, so idle-closing proxies keep them open."""

from collections.abc import AsyncIterator

import anyio
from tests.chat_helpers import parse_sse

from app.api.sse import HEARTBEAT, EventStreamResponse
from app.services.chat import ChatEvent


async def run(response: EventStreamResponse) -> list[bytes]:
    sent: list[bytes] = []

    async def receive() -> dict:
        await anyio.sleep_forever()
        return {}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.body":
            sent.append(message["body"])

    scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "method": "POST", "headers": []}
    await response(scope, receive, send)
    return sent


async def test_a_quiet_reply_gets_heartbeats_and_cleanup_still_runs() -> None:
    closed: list[str] = []

    async def events() -> AsyncIterator[ChatEvent]:
        try:
            yield ChatEvent("start", {"n": 1})
            await anyio.sleep(0.35)  # a held document answer: nothing to send
            yield ChatEvent("done", {"n": 2})
        finally:
            closed.append("events")

    async def on_close() -> None:
        closed.append("turn")

    body = await run(EventStreamResponse(events(), on_close, heartbeat_seconds=0.1))
    assert body.count(HEARTBEAT) >= 2
    assert [name for name, _ in parse_sse(b"".join(body).decode()) if name] == ["start", "done"]
    assert closed == ["events", "turn"]


async def test_a_busy_reply_gets_no_heartbeat() -> None:
    async def events() -> AsyncIterator[ChatEvent]:
        for n in range(10):
            yield ChatEvent("token", {"text": str(n)})
            await anyio.sleep(0.01)

    async def on_close() -> None:
        pass

    body = await run(EventStreamResponse(events(), on_close, heartbeat_seconds=0.1))
    assert HEARTBEAT not in body
