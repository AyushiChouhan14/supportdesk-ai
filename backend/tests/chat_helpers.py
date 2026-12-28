import json
import math
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

import anyio
from sqlalchemy.ext.asyncio import AsyncSession
from tests.documents_helpers import make_document

from app.core.documents import DocumentStatus
from app.llm.client import LlmClient
from app.llm.embeddings import EMBEDDING_DIMENSION
from app.llm.providers import (
    ChatMessage,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolCalls,
    ToolChoice,
    ToolSpec,
    Usage,
)
from app.models import Chunk, Document, Tenant

KEYWORDS = (
    "return",
    "innerwear",
    "refund",
    "shipping",
    "free",
    "size",
    "exchange",
    "days",
    "delivery",
    "approve",
)


class KeywordEmbedder:
    """Puts each known keyword on its own axis, so cosine similarity reflects shared
    keywords. Text with none of them lands near-orthogonal to everything (weak evidence)."""

    dimension = EMBEDDING_DIMENSION
    max_tokens = 128

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def count_tokens(self, text: str) -> int:
        return len(text.split()) + 2

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self.vector(text) for text in texts]

    @staticmethod
    def vector(text: str) -> list[float]:
        lowered = text.lower()
        values = [0.0] * EMBEDDING_DIMENSION
        values[0] = 0.1  # never a zero vector
        for axis, keyword in enumerate(KEYWORDS, start=1):
            if keyword in lowered:
                values[axis] = 1.0
        norm = math.sqrt(sum(v * v for v in values))
        return [v / norm for v in values]


async def make_ready_document(
    session: AsyncSession,
    tenant: Tenant,
    sections: Sequence[tuple[str, str]],
    *,
    title: str = "Return policy",
) -> tuple[Document, list[Chunk]]:
    """A processed document whose chunks are (heading, body) pairs, embedded by keyword."""
    document = await make_document(
        session,
        tenant,
        data=f"{title} {uuid.uuid4()}".encode(),
        status=DocumentStatus.READY,
        title=title,
        store_file=False,
    )
    chunks = []
    for position, (heading, body) in enumerate(sections):
        path = f"{title} > {heading}"
        content = f"{path}\n{body}"
        chunks.append(
            Chunk(
                tenant_id=tenant.id,
                document_id=document.id,
                position=position,
                heading=path,
                token_count=len(content.split()) + 2,
                content=content,
                embedding=KeywordEmbedder.vector(content),
            )
        )
    session.add_all(chunks)
    await session.flush()
    return document, chunks


POLICY_SECTIONS = (
    ("Return window", "You can return an item within 14 days of delivery."),
    ("Innerwear", "Innerwear is not returnable, for hygiene reasons."),
    ("Refunds", "Every refund needs approval from a support agent. Refunds take 5 to 7 days."),
)


# A step in a scripted reply: text to stream, a Usage report, tool calls, an exception to
# raise, or a number of seconds to stall for.
Step = str | Usage | ToolCalls | Exception | float


@dataclass
class ScriptedProvider:
    """Plays one script per call, in order. Records the prompts and tool offers it got."""

    scripts: list[list[Step]]
    name: str = "scripted"
    model: str = "scripted-model"
    calls: list[list[ChatMessage]] = field(default_factory=list)
    # (tool names offered, tool_choice) for each call; ([], None) when none were offered.
    offers: list[tuple[list[str], str | None]] = field(default_factory=list)
    closed: int = 0
    # Pauses (float steps) reached so far, so a test can act while the model is writing.
    sleeps: int = 0

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int,
        temperature: float,
        tools: Sequence[ToolSpec] | None = None,
        tool_choice: ToolChoice = "auto",
    ) -> AsyncIterator[StreamEvent]:
        self.calls.append(list(messages))
        names = [tool["function"]["name"] for tool in tools or []]
        self.offers.append((names, tool_choice if tools else None))
        script = self.scripts[min(len(self.calls), len(self.scripts)) - 1]
        try:
            for step in script:
                if isinstance(step, Exception):
                    raise step
                if isinstance(step, float):
                    self.sleeps += 1
                    await anyio.sleep(step)
                elif isinstance(step, Usage | ToolCalls):
                    yield step
                else:
                    yield TextDelta(step)
        finally:
            self.closed += 1


def tool_step(*calls: tuple[str, dict | str]) -> ToolCalls:
    """Tool calls as a script step: (name, arguments as a dict or raw JSON text)."""
    return ToolCalls(
        tuple(
            ToolCall(
                id=f"call_{uuid.uuid4().hex[:8]}",
                name=name,
                arguments=arguments if isinstance(arguments, str) else json.dumps(arguments),
            )
            for name, arguments in calls
        )
    )


SCRIPTED_USAGE = Usage(120, 9)


def reply_script(*words: str, usage: Usage | None = SCRIPTED_USAGE) -> list[Step]:
    steps: list[Step] = list(words)
    if usage is not None:
        steps.append(usage)
    return steps


@dataclass
class RecordingSleep:
    delays: list[float] = field(default_factory=list)

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


def make_llm(primary: ScriptedProvider, fallback: ScriptedProvider | None = None, **options):
    sleep = RecordingSleep()
    defaults = {"max_retries": 2, "first_token_timeout": 2, "idle_timeout": 2, "total_timeout": 10}
    client = LlmClient(primary, fallback, sleep=sleep, **{**defaults, **options})
    return client, sleep


def parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        name, data = "", ""
        for line in block.split("\n"):
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        events.append((name, json.loads(data) if data else {}))
    return events


def streamed_text(events: list[tuple[str, dict]]) -> str:
    return "".join(data["text"] for name, data in events if name == "token")
