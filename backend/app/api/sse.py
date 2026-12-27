import json
from collections.abc import AsyncIterator, Awaitable, Callable

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.services.chat import ChatEvent

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    # Tells nginx-style proxies not to buffer the stream.
    "X-Accel-Buffering": "no",
}


def encode(event: ChatEvent) -> bytes:
    # json.dumps escapes newlines, so each event's data stays on one line.
    data = json.dumps(event.data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event.event}\ndata: {data}\n\n".encode()


async def _encoded(events: AsyncIterator[ChatEvent]) -> AsyncIterator[bytes]:
    async for event in events:
        yield encode(event)


class EventStreamResponse(StreamingResponse):
    """Server-sent events with guaranteed cleanup.

    If the client disconnects before the stream starts, the event generator never runs,
    so its own ``finally`` never runs either; ``on_close`` covers that case.
    """

    media_type = "text/event-stream"

    def __init__(
        self, events: AsyncIterator[ChatEvent], on_close: Callable[[], Awaitable[None]]
    ) -> None:
        self._events = events
        self._on_close = on_close
        super().__init__(_encoded(events), headers=SSE_HEADERS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._events.aclose()  # type: ignore[attr-defined]
                await self._on_close()
