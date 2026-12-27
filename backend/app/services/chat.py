"""One chat turn: save the question, retrieve, decide on the evidence, stream and save the reply.

``begin_turn`` runs inside the request, so ownership, rate limit and lock problems become
normal HTTP errors. ``run_turn`` is the streamed part. It uses its own short database
sessions, so no connection is held while the model is writing.
"""

import logging
import secrets
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import anyio
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.chat import Evidence, Language, MessageStatus, Sender
from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnprocessableError,
)
from app.llm.client import CallStats, LlmClient
from app.llm.embeddings import Embedder
from app.llm.prompts import NO_ANSWER, HistoryTurn, PromptSource, build_messages, cited_numbers
from app.llm.providers import LlmError
from app.models import Conversation, LlmUsage, Message, Tenant, User
from app.repositories import conversations
from app.schemas.chat import MessageOut, SourceOut
from app.services import retrieval
from app.services.conversations import CONVERSATION_NOT_FOUND, message_out
from app.services.ingestion import SessionFactory
from app.services.language import detect_language, small_talk
from app.services.rate_limit import check_chat_allowed
from app.services.retrieval import Retrieval, RetrievedChunk

logger = logging.getLogger(__name__)

EmbedderFactory = Callable[[], Embedder]

TITLE_CHARS = 80
LOCK_TTL_SECONDS = 180
UNCITED_SOURCES_SHOWN = 3
REPLY_IN_PROGRESS = "A reply is already being written in this conversation"
NOTHING_TO_RETRY = "There's no question to answer again yet"
REPLY_FAILED = "Sorry, I couldn't finish this reply. Please try again."

GREETING_REPLY = {
    Language.ENGLISH: (
        "Hi! I can help with returns, exchanges, refunds, shipping and sizes. "
        "What would you like to know?"
    ),
    Language.HINGLISH: (
        "Hi! Main returns, exchange, refund, shipping aur size ke baare mein madad kar sakta "
        "hoon. Aap kya jaanna chahte hain?"
    ),
    Language.HINDI: (
        "नमस्ते! मैं रिटर्न, एक्सचेंज, रिफंड, शिपिंग और साइज़ के बारे में मदद कर सकता हूँ। आप क्या जानना चाहते हैं?"
    ),
}
THANKS_REPLY = {
    Language.ENGLISH: "You're welcome! Is there anything else I can help with?",
    Language.HINGLISH: "Aapka swagat hai! Kya main kisi aur cheez mein madad kar sakta hoon?",
    Language.HINDI: "आपका स्वागत है! क्या मैं किसी और चीज़ में मदद कर सकता हूँ?",
}
WEAK_EVIDENCE_REPLY = {
    Language.ENGLISH: (
        "I couldn't find this in our help articles, so I'd rather not guess. "
        "Would you like to talk to a person from our support team?"
    ),
    Language.HINGLISH: (
        "Mujhe yeh hamare help articles mein nahi mila, isliye main guess nahi karna chahta. "
        "Kya aap hamari support team se baat karna chahenge?"
    ),
    Language.HINDI: (
        "मुझे यह हमारे सहायता लेखों में नहीं मिला, इसलिए मैं अनुमान नहीं लगाना चाहता। "
        "क्या आप हमारी सपोर्ट टीम से बात करना चाहेंगे?"
    ),
}

_RELEASE_LOCK = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) "
    "else return 0 end"
)


@dataclass(frozen=True)
class ChatEvent:
    event: str
    data: dict[str, Any]


@dataclass
class ReplyLock:
    """One reply at a time per conversation. Expires on its own if the process dies."""

    redis: Redis
    key: str
    token: str

    async def release(self) -> None:
        try:
            await self.redis.eval(_RELEASE_LOCK, 1, self.key, self.token)
        except RedisError as exc:
            logger.warning("could not release reply lock", extra={"error_type": type(exc).__name__})


async def _acquire_lock(
    redis: Redis, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> ReplyLock:
    key = f"chat:reply-lock:{tenant_id}:{conversation_id}"
    token = secrets.token_hex(16)
    try:
        acquired = await redis.set(key, token, nx=True, ex=LOCK_TTL_SECONDS)
    except RedisError as exc:
        raise ServiceUnavailableError("Chat is temporarily unavailable") from exc
    if not acquired:
        raise ConflictError(REPLY_IN_PROGRESS)
    return ReplyLock(redis, key, token)


@dataclass
class Turn:
    tenant_id: uuid.UUID
    customer_id: uuid.UUID
    conversation_id: uuid.UUID
    store_name: str
    question: str
    language: Language
    user_message: MessageOut
    history: list[HistoryTurn]
    lock: ReplyLock


def _title(content: str) -> str:
    line = " ".join(content.split())
    return line if len(line) <= TITLE_CHARS else line[: TITLE_CHARS - 1].rstrip() + "…"


def _history(rows: list[Message]) -> list[HistoryTurn]:
    return [
        HistoryTurn(row.sender, row.content)
        for row in rows
        if row.sender == Sender.CUSTOMER or (row.status == MessageStatus.COMPLETE and row.content)
    ]


async def begin_turn(
    session: AsyncSession,
    redis: Redis,
    settings: Settings,
    customer: User,
    conversation_id: uuid.UUID,
    content: str | None,
) -> Turn:
    """Saves the customer's message (or, for a retry, removes the last reply) and takes the
    conversation's reply lock. The caller must run ``run_turn``, which releases it."""
    conversation = await conversations.get_for_customer(
        session, customer.tenant_id, customer.id, conversation_id, for_update=True
    )
    if conversation is None:
        raise NotFoundError(CONVERSATION_NOT_FOUND)
    await check_chat_allowed(redis, settings, tenant_id=customer.tenant_id, user_id=customer.id)
    lock = await _acquire_lock(redis, customer.tenant_id, conversation.id)
    try:
        rows = await conversations.messages(session, customer.tenant_id, conversation.id)
        if content is None:
            index = next(
                (i for i in range(len(rows) - 1, -1, -1) if rows[i].sender == Sender.CUSTOMER),
                None,
            )
            if index is None:
                raise UnprocessableError(NOTHING_TO_RETRY)
            question = rows[index]
            await conversations.delete_messages(
                session, customer.tenant_id, [row.id for row in rows[index + 1 :]]
            )
            earlier = rows[:index]
        else:
            question = Message(
                tenant_id=customer.tenant_id,
                conversation_id=conversation.id,
                sender=Sender.CUSTOMER.value,
                content=content,
                language=detect_language(content).value,
            )
            session.add(question)
            earlier = rows
            if conversation.title is None:
                conversation.title = _title(content)
        conversation.updated_at = func.now()
        store_name = await session.scalar(
            select(Tenant.name).where(Tenant.id == customer.tenant_id)
        )
        await session.flush()
        user_message = message_out(question)
        await session.commit()
    except BaseException:
        with anyio.CancelScope(shield=True):
            await lock.release()
        raise
    return Turn(
        tenant_id=customer.tenant_id,
        customer_id=customer.id,
        conversation_id=conversation.id,
        store_name=store_name or "our store",
        question=question.content,
        language=detect_language(question.content),
        user_message=user_message,
        history=_history(earlier),
        lock=lock,
    )


def _excerpt(chunk: RetrievedChunk) -> str:
    # Chunks start with their heading path; the UI shows title and heading separately.
    content = chunk.content
    if chunk.heading and content.startswith(chunk.heading):
        content = content[len(chunk.heading) :]
    return content.strip()


def _source_out(number: int, chunk: RetrievedChunk, cited: bool) -> SourceOut:
    return SourceOut(
        number=number,
        document_id=chunk.document_id,
        chunk_id=chunk.chunk_id,
        title=chunk.title,
        heading=chunk.heading,
        page=chunk.page,
        excerpt=_excerpt(chunk),
        cited=cited,
    )


_USAGE_STATUS = {
    MessageStatus.COMPLETE: "ok",
    MessageStatus.STOPPED: "stopped",
    MessageStatus.FAILED: "failed",
}


@dataclass
class _Reply:
    turn: Turn
    session_factory: SessionFactory
    text: str = ""
    evidence: Evidence | None = None
    provided: list[RetrievedChunk] = field(default_factory=list)
    found: Retrieval | None = None
    stats: CallStats | None = None
    saved: bool = False

    def sources(self, *, final: bool) -> list[SourceOut]:
        if not final:
            return [_source_out(n, c, False) for n, c in enumerate(self.provided, start=1)]
        cited = cited_numbers(self.text, len(self.provided))
        if cited:
            return [_source_out(n, self.provided[n - 1], True) for n in cited]
        return [
            _source_out(n, c, False)
            for n, c in enumerate(self.provided[:UNCITED_SOURCES_SHOWN], start=1)
        ]

    async def save(self, status: MessageStatus) -> MessageOut:
        if self.stats is not None:
            self.stats.finish()
        sources = [source.model_dump(mode="json") for source in self.sources(final=True)]
        turn = self.turn
        async with self.session_factory() as session:
            message = Message(
                tenant_id=turn.tenant_id,
                conversation_id=turn.conversation_id,
                sender=Sender.ASSISTANT.value,
                content=self.text.strip(),
                status=status.value,
                evidence=self.evidence.value if self.evidence else None,
                language=turn.language.value,
                sources=sources or None,
            )
            session.add(message)
            await session.flush()
            if self.stats is not None and self.stats.attempts:
                session.add(
                    LlmUsage(
                        tenant_id=turn.tenant_id,
                        conversation_id=turn.conversation_id,
                        message_id=message.id,
                        provider=self.stats.provider,
                        model=self.stats.model,
                        prompt_tokens=self.stats.prompt_tokens,
                        completion_tokens=self.stats.completion_tokens,
                        tokens=self.stats.total_tokens,
                        usage_reported=self.stats.usage_reported,
                        latency_ms=self.stats.latency_ms,
                        first_token_ms=self.stats.first_token_ms,
                        attempts=self.stats.attempts,
                        used_fallback=self.stats.used_fallback,
                        status=_USAGE_STATUS[status],
                    )
                )
            await session.execute(
                update(Conversation)
                .where(
                    Conversation.tenant_id == turn.tenant_id,
                    Conversation.id == turn.conversation_id,
                )
                .values(updated_at=func.now())
            )
            await session.commit()
            saved = message_out(message)
        self.saved = True
        self._log(saved, status)
        return saved

    def _log(self, message: MessageOut, status: MessageStatus) -> None:
        stats = self.stats
        found = self.found
        logger.info(
            "chat reply",
            extra={
                "tenant_id": str(self.turn.tenant_id),
                "conversation_id": str(self.turn.conversation_id),
                "message_id": str(message.id),
                "status": status.value,
                "evidence": self.evidence.value if self.evidence else None,
                "language": self.turn.language.value,
                "best_similarity": round(found.best_similarity, 3)
                if found and found.best_similarity is not None
                else None,
                "text_matches": found.text_matches if found else None,
                "provider": stats.provider if stats else None,
                "model": stats.model if stats else None,
                "attempts": stats.attempts if stats else 0,
                "used_fallback": stats.used_fallback if stats else False,
                "prompt_tokens": stats.prompt_tokens if stats else 0,
                "completion_tokens": stats.completion_tokens if stats else 0,
                "usage_reported": stats.usage_reported if stats else False,
                "latency_ms": stats.latency_ms if stats else None,
                "first_token_ms": stats.first_token_ms if stats else None,
            },
        )

    async def fixed(
        self, replies: dict[Language, str], evidence: Evidence
    ) -> AsyncIterator[ChatEvent]:
        self.text = replies[self.turn.language]
        self.evidence = evidence
        self.provided = []
        yield ChatEvent("token", {"text": self.text})
        message = await self.save(MessageStatus.COMPLETE)
        yield ChatEvent("done", {"message": message.model_dump(mode="json")})


async def run_turn(
    turn: Turn,
    *,
    session_factory: SessionFactory,
    embedder_factory: EmbedderFactory,
    llm: LlmClient,
) -> AsyncIterator[ChatEvent]:
    """Streams ``start``, then ``sources`` and ``token`` events, then ``done`` or ``error``.

    If the customer stops the reply (the connection closes), the partial reply is saved as
    stopped. The reply lock is always released.
    """
    reply = _Reply(turn, session_factory)
    try:
        yield ChatEvent(
            "start",
            {
                "conversation_id": str(turn.conversation_id),
                "user_message": turn.user_message.model_dump(mode="json"),
            },
        )
        kind = small_talk(turn.question)
        if kind is not None:
            replies = THANKS_REPLY if kind == "thanks" else GREETING_REPLY
            async for event in reply.fixed(replies, Evidence.NONE):
                yield event
            return

        embedder = await anyio.to_thread.run_sync(embedder_factory)
        async with session_factory() as session:
            found = await retrieval.retrieve(session, embedder, turn.tenant_id, turn.question)
        reply.found = found
        if found.evidence is Evidence.WEAK:
            async for event in reply.fixed(WEAK_EVIDENCE_REPLY, Evidence.WEAK):
                yield event
            return

        sources = [
            PromptSource(number=n, title=c.title, heading=c.heading, content=c.content)
            for n, c in enumerate(found.chunks, start=1)
        ]
        messages = build_messages(
            store_name=turn.store_name,
            language=turn.language,
            sources=sources,
            history=turn.history,
            question=turn.question,
        )
        reply.stats = CallStats()
        stream = llm.stream(messages, reply.stats)
        pending = ""
        answered = False
        try:
            async for text in stream:
                if answered:
                    reply.text += text
                    yield ChatEvent("token", {"text": text})
                    continue
                # Hold back the start of the reply until it can't be NO_ANSWER.
                pending += text
                head = pending.lstrip()
                if len(head) < len(NO_ANSWER) and NO_ANSWER.startswith(head):
                    continue
                if head.startswith(NO_ANSWER):
                    break
                answered = True
                reply.evidence = Evidence.STRONG
                reply.provided = found.chunks
                yield ChatEvent(
                    "sources",
                    {
                        "evidence": Evidence.STRONG.value,
                        "sources": [s.model_dump(mode="json") for s in reply.sources(final=False)],
                    },
                )
                reply.text = head
                yield ChatEvent("token", {"text": head})
        finally:
            with anyio.CancelScope(shield=True):
                await stream.aclose()

        if not answered:
            # The model found no answer in the sources, or wrote nothing.
            async for event in reply.fixed(WEAK_EVIDENCE_REPLY, Evidence.WEAK):
                yield event
            return
        message = await reply.save(MessageStatus.COMPLETE)
        yield ChatEvent("done", {"message": message.model_dump(mode="json")})
    except LlmError as exc:
        logger.warning("chat reply failed", extra={"error_type": type(exc).__name__})
        message = await reply.save(MessageStatus.FAILED)
        yield ChatEvent(
            "error", {"detail": REPLY_FAILED, "message": message.model_dump(mode="json")}
        )
    except Exception:
        logger.exception("chat reply failed")
        failed: MessageOut | None = None
        if not reply.saved:
            try:
                failed = await reply.save(MessageStatus.FAILED)
            except Exception:
                logger.exception("could not save the failed reply")
        yield ChatEvent(
            "error",
            {"detail": REPLY_FAILED, "message": failed.model_dump(mode="json") if failed else None},
        )
    except BaseException:
        # Stop button (client disconnect) or shutdown: keep what was written so far.
        if not reply.saved:
            with anyio.CancelScope(shield=True):
                try:
                    await reply.save(MessageStatus.STOPPED)
                except Exception:
                    logger.exception("could not save the stopped reply")
        raise
    finally:
        with anyio.CancelScope(shield=True):
            await turn.lock.release()
