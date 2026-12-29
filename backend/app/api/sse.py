import json
import time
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

# A comment line, ignored by every SSE reader. Sent while a reply is quiet (a document
# answer is held until every sentence is checked), so proxies that close idle
# connections (Next.js rewrites after 30 s, many load balancers after 60 s) keep it open.
HEARTBEAT = b": keep-alive\n\n"
HEARTBEAT_SECONDS = 15.0


def encode(event: ChatEvent) -> bytes:
    # json.dumps escapes newlines, so each event's data stays on one line.
    data = json.dumps(event.data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event.event}\ndata: {data}\n\n".encode()


async def _encoded(events: AsyncIterator[ChatEvent]) -> AsyncIterator[bytes]:
    async for event in events:
        yield encode(event)


class EventStreamResponse(StreamingResponse):
    """Server-sent events with guaranteed cleanup and a heartbeat while quiet.

    If the client disconnects before the stream starts, the event generator never runs,
    so its own ``finally`` never runs either; ``on_close`` covers that case.
    """

    media_type = "text/event-stream"

    def __init__(
        self,
        events: AsyncIterator[ChatEvent],
        on_close: Callable[[], Awaitable[None]],
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
    ) -> None:
        self._events = events
        self._on_close = on_close
        self._heartbeat_seconds = heartbeat_seconds
        super().__init__(_encoded(events), headers=SSE_HEADERS)

    async def stream_response(self, send: Send) -> None:
        await send(
            {"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers}
        )
        lock = anyio.Lock()
        last_sent = time.monotonic()

        async def body(chunk: bytes) -> None:
            nonlocal last_sent
            async with lock:
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
                last_sent = time.monotonic()

        async def heartbeat() -> None:
            while True:
                await anyio.sleep(self._heartbeat_seconds - (time.monotonic() - last_sent))
                if time.monotonic() - last_sent >= self._heartbeat_seconds:
                    await body(HEARTBEAT)

        # The events are read in this task, never the heartbeat's, so the generator's
        # cleanup runs where it started.
        async with anyio.create_task_group() as group:
            group.start_soon(heartbeat)
            async for chunk in self.body_iterator:
                await body(chunk if isinstance(chunk, bytes) else bytes(chunk))
            group.cancel_scope.cancel()
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._events.aclose()  # type: ignore[attr-defined]
                await self._on_close()
