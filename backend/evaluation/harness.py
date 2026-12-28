"""Builds the evaluation database and drives the real app in-process.

Import this only after ``config.prepare_environment``: it imports the app, which binds its
database engine to DATABASE_URL on import.
"""

import json
import logging
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine.url import make_url

from app.api.deps import (
    get_embedder_factory,
    get_ingestion_enqueuer,
    get_llm,
    get_suggestion_enqueuer,
)
from app.core.config import ROOT_DIR, Settings
from app.core.redis import get_redis
from app.core.security import create_access_token
from app.core.storage import get_storage
from app.db.seed import seed
from app.db.session import SessionLocal, engine
from app.llm.client import CallStats, LlmClient
from app.llm.embeddings import Embedder, get_embedder
from app.llm.providers import (
    ChatMessage,
    ChatProvider,
    MockProvider,
    OpenAICompatibleProvider,
    ToolCalls,
    ToolChoice,
    ToolSpec,
)
from app.main import app
from app.models import ActionRequest, LlmUsage, Message, Tenant, User
from evaluation.chunkers import Strategy, rechunk_tenant
from evaluation.config import DATA_DIR, EVAL_DB_SUFFIX, EvalConfigError, EvalTargets
from evaluation.throttle import RateLimitTracker

BACKEND_DIR = ROOT_DIR / "backend"
STATE_PATH = DATA_DIR / "state.json"


def reset_database(targets: EvalTargets) -> None:
    """Drops and recreates the evaluation database, then migrates it. Only ever touches a
    database whose name ends in ``_eval``."""
    url = make_url(targets.database_url)
    name = url.database or ""
    if not name.endswith(EVAL_DB_SUFFIX):
        raise EvalConfigError(f"Refusing to reset {name!r}")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            connection.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.attributes["database_url"] = targets.database_url
    command.upgrade(alembic_cfg, "head")
    shutil.rmtree(targets.upload_dir, ignore_errors=True)
    targets.upload_dir.mkdir(parents=True, exist_ok=True)


async def seed_database(settings: Settings) -> None:
    async with SessionLocal() as session:
        await seed(session, settings, storage=get_storage(settings))
    write_state({"seeded_at": datetime.now(UTC).isoformat()})


def read_state() -> dict[str, Any]:
    return json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {}


def write_state(update: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(read_state() | update, indent=2))


async def tenant_id(slug: str) -> uuid.UUID:
    async with SessionLocal() as session:
        found = await session.scalar(select(Tenant.id).where(Tenant.slug == slug))
    if found is None:
        raise EvalConfigError(f"Store {slug!r} isn't seeded. Run: python -m evaluation setup")
    return found


async def rechunk(settings: Settings, embedder: Embedder, strategy: Strategy) -> dict[str, int]:
    counts = {}
    for slug in ("drapeo", "saanjh"):
        tid = await tenant_id(slug)
        async with SessionLocal() as session:
            counts[slug] = await rechunk_tenant(
                session, get_storage(settings), embedder, tid, strategy
            )
    write_state({"strategy": strategy})
    return counts


def load_embedder(settings: Settings) -> Embedder:
    return get_embedder(settings)


class RecordingLlmClient(LlmClient):
    """Keeps what the model wrote, so a reply the app replaced can still be judged."""

    written: list[str]

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        stats: CallStats,
        *,
        tools: Sequence[ToolSpec] | None = None,
        tool_choice: ToolChoice = "auto",
    ) -> AsyncIterator[str | ToolCalls]:
        self.written.append("")
        async for item in super().stream(messages, stats, tools=tools, tool_choice=tool_choice):
            if isinstance(item, str):
                self.written[-1] += item
            yield item


class BlockLog(logging.Filter):
    """Collects the app's "reply replaced" log lines by conversation, without printing them
    or any other INFO line of the chat service."""

    def __init__(self) -> None:
        super().__init__()
        self.by_conversation: dict[str, list[dict[str, Any]]] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        if record.getMessage() == "reply replaced":
            fields = ("problem", "reason", "count", "cited", "sources_sent")
            entry = {name: getattr(record, name, None) for name in fields}
            self.by_conversation.setdefault(record.conversation_id, []).append(entry)  # type: ignore[attr-defined]
            return False
        return record.levelno >= logging.WARNING


CHAT_LOGGER = "app.services.chat"


def build_llm(settings: Settings, *, mock_llm: bool) -> tuple[RecordingLlmClient, RateLimitTracker]:
    """The app's own client, minus retries and fallback: a 429 must reach the harness (it
    waits and re-asks), and every answer must come from the one model being evaluated."""
    tracker = RateLimitTracker(httpx.AsyncHTTPTransport())
    if mock_llm:
        primary: ChatProvider = MockProvider(0)
    else:
        assert settings.llm_base_url and settings.llm_model
        primary = OpenAICompatibleProvider(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value() if settings.llm_api_key else None,
            model=settings.llm_model,
            connect_timeout=settings.llm_connect_timeout_seconds,
            idle_timeout=settings.llm_idle_timeout_seconds,
            transport=tracker,
        )
    client = RecordingLlmClient(
        primary,
        None,
        max_retries=0,
        first_token_timeout=settings.llm_first_token_timeout_seconds,
        idle_timeout=settings.llm_idle_timeout_seconds,
        total_timeout=settings.llm_total_timeout_seconds,
        max_output_tokens=settings.llm_max_output_tokens,
        temperature=settings.llm_temperature,
    )
    client.written = []
    return client, tracker


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in body.strip().split("\n\n"):
        name, data = "", ""
        for line in block.split("\n"):
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        if name:
            events.append((name, json.loads(data) if data else {}))
    return events


@dataclass
class TurnResult:
    http_status: int
    latency_ms: int
    message: dict[str, Any] | None
    error: str | None
    conversation_id: uuid.UUID | None = None
    # The app's reply checks that replaced this reply, and what the model had written.
    blocks: list[dict[str, Any]] = field(default_factory=list)
    model_text: str | None = None

    @property
    def failed(self) -> bool:
        return (
            self.error is not None
            or self.message is None
            or (self.message.get("status") != "complete")
        )


class EvalApp:
    """The FastAPI app with evaluation dependencies: the given LLM client and embedder, the
    evaluation Redis, and no Celery (ingestion and suggested replies are recorded only)."""

    def __init__(self, settings: Settings, llm: RecordingLlmClient, embedder: Embedder) -> None:
        self.settings = settings
        self.llm = llm
        self.embedder = embedder
        self.redis = Redis.from_url(settings.redis_url, decode_responses=True)
        self.ingestion_requests: list[tuple[uuid.UUID, uuid.UUID]] = []
        self.client: httpx.AsyncClient | None = None
        self.block_log = BlockLog()
        self._chat_level = logging.NOTSET

    async def __aenter__(self) -> "EvalApp":
        chat_logger = logging.getLogger(CHAT_LOGGER)
        self._chat_level = chat_logger.level
        chat_logger.setLevel(logging.INFO)
        chat_logger.addFilter(self.block_log)
        app.dependency_overrides[get_llm] = lambda: self.llm
        app.dependency_overrides[get_embedder_factory] = lambda: lambda: self.embedder
        app.dependency_overrides[get_redis] = lambda: self.redis
        app.dependency_overrides[get_ingestion_enqueuer] = lambda: self._record_ingestion
        app.dependency_overrides[get_suggestion_enqueuer] = lambda: lambda *_: None
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval", timeout=300
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        if self.client is not None:
            await self.client.aclose()
        app.dependency_overrides.clear()
        chat_logger = logging.getLogger(CHAT_LOGGER)
        chat_logger.removeFilter(self.block_log)
        chat_logger.setLevel(self._chat_level)
        await self.llm.aclose()
        await self.redis.aclose()
        await engine.dispose()

    def _record_ingestion(self, tenant: uuid.UUID, document: uuid.UUID) -> None:
        self.ingestion_requests.append((tenant, document))

    @property
    def http(self) -> httpx.AsyncClient:
        assert self.client is not None, "use EvalApp as an async context manager"
        return self.client

    async def user(self, slug: str, email: str) -> User:
        async with SessionLocal() as session:
            found = await session.scalar(
                select(User)
                .join(Tenant, Tenant.id == User.tenant_id)
                .where(Tenant.slug == slug, User.email == email)
            )
        if found is None:
            raise EvalConfigError(f"{email} isn't seeded. Run: python -m evaluation setup")
        return found

    @staticmethod
    def headers(user: User) -> dict[str, str]:
        token = create_access_token(user_id=user.id, tenant_id=user.tenant_id, role=user.role)
        return {"Authorization": f"Bearer {token}"}

    async def ask(self, user: User, question: str) -> TurnResult:
        """One question in a new conversation, through the real chat endpoint."""
        headers = self.headers(user)
        created = await self.http.post("/conversations", headers=headers)
        created.raise_for_status()
        conversation_id = uuid.UUID(created.json()["id"])
        self.llm.written.clear()
        started = time.perf_counter()
        response = await self.http.post(
            f"/conversations/{conversation_id}/messages",
            json={"content": question},
            headers=headers,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        if response.status_code != 200:
            return TurnResult(
                response.status_code, latency_ms, None, response.text[:300], conversation_id
            )
        message, error = None, None
        for name, data in parse_sse(response.text):
            if name == "done":
                message = data["message"]
            elif name == "error":
                error = data.get("detail") or "error"
                message = data.get("message")
        blocks = self.block_log.by_conversation.pop(str(conversation_id), [])
        model_text = (
            " ‖ ".join(t.strip() for t in self.llm.written if t.strip()) if blocks else None
        )
        return TurnResult(200, latency_ms, message, error, conversation_id, blocks, model_text)

    async def message_details(self, message_id: str) -> tuple[list[dict[str, Any]], dict | None]:
        """The reply's tool calls and its LLM usage row, if it called the model."""
        async with SessionLocal() as session:
            row = await session.scalar(select(Message).where(Message.id == uuid.UUID(message_id)))
            usage = await session.scalar(
                select(LlmUsage).where(LlmUsage.message_id == uuid.UUID(message_id))
            )
        calls = [
            {
                "name": c.get("name"),
                "status": c.get("status"),
                "order_numbers": c.get("order_numbers"),
            }
            for c in (row.tool_calls if row and row.tool_calls else [])
        ]
        usage_out = None
        if usage is not None:
            usage_out = {
                "model": usage.model,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "tokens": usage.tokens,
                "usage_reported": usage.usage_reported,
                "first_token_ms": usage.first_token_ms,
                "latency_ms": usage.latency_ms,
                "attempts": usage.attempts,
            }
        return calls, usage_out

    async def action_request_count(self) -> int:
        async with SessionLocal() as session:
            return await session.scalar(select(func.count()).select_from(ActionRequest)) or 0

    async def message_count(self, conversation_id: uuid.UUID) -> int:
        async with SessionLocal() as session:
            return (
                await session.scalar(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.conversation_id == conversation_id)
                )
                or 0
            )
