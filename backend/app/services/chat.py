"""One chat turn: save the question, route it (order tools or documents), stream and save the reply.

``begin_turn`` runs inside the request, so ownership, rate limit and lock problems become
normal HTTP errors. ``run_turn`` is the streamed part. It uses its own short database
sessions, so no connection is held while the model is writing.
"""

import logging
import secrets
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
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
from app.core.order_status import ORDER_NUMBER
from app.core.security import GuestClaims
from app.core.tickets import TicketReason
from app.llm.client import CallStats, LlmClient
from app.llm.embeddings import Embedder
from app.llm.prompts import (
    NO_ANSWER,
    HistoryTurn,
    PromptSource,
    build_messages,
    build_tool_messages,
    cited_numbers,
)
from app.llm.providers import ChatMessage, LlmError, ToolCall, ToolCalls, ToolChoice
from app.models import Conversation, LlmUsage, Message, Tenant, User
from app.repositories import conversations
from app.schemas.chat import MessageOut, SourceOut
from app.services import llm_budget, retrieval
from app.services.conversations import CONVERSATION_NOT_FOUND, message_out
from app.services.grounding import (
    DOCUMENT_ORDER_TRIGGER,
    DOCUMENT_TRIGGER,
    Grounding,
    check_grounding,
)
from app.services.ingestion import SessionFactory
from app.services.intent import asks_to_skip_approval, is_follow_up, is_order_question
from app.services.language import detect_language, small_talk
from app.services.llm_budget import TokenReservation
from app.services.order_tools import (
    MAX_TOOL_CALLS_PER_MESSAGE,
    TOOL_SPECS,
    ToolContext,
    limit_reached,
    log_tool_call,
    run_tool,
)
from app.services.rate_limit import check_chat_allowed
from app.services.reply_guard import (
    ACTION_TRIGGER,
    DATE_UNAVAILABLE,
    ORDER_TRIGGER,
    Facts,
    Problem,
    SentenceGate,
    check_sentence,
    delivery_reply,
    eligibility_reply,
    missing_statuses,
    request_sentence,
)
from app.services.retrieval import Retrieval, RetrievedChunk
from app.services.ticket_intake import SuggestionEnqueue, hand_to_worker, open_ticket
from app.services.widget_limits import check_guest_message_allowed, reserve_guest_budget

logger = logging.getLogger(__name__)

EmbedderFactory = Callable[[], Embedder]

TITLE_CHARS = 80
LOCK_TTL_SECONDS = 180
UNCITED_SOURCES_SHOWN = 3
REPLY_IN_PROGRESS = "A reply is already being written in this conversation"
NOTHING_TO_RETRY = "There's no question to answer again yet"
AGENT_REPLIED = "Our support team has already replied here. Send a new message instead."
REPLY_FAILED = "Sorry, I couldn't finish this reply. Please try again."
REPLY_BUSY = "The assistant is busy right now. Please try again later."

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

# Widget guests: no order lookups and no tickets, so these point them to signing in.
SIGN_IN_REPLY = {
    Language.ENGLISH: (
        "I can only look up orders for signed-in customers. Please sign in to ask about "
        "your orders, returns or refunds."
    ),
    Language.HINGLISH: (
        "Orders dekhne ke liye pehle sign in kijiye. Sign in ke baad main aapke order, "
        "return ya refund ke baare mein bata sakta hoon."
    ),
    Language.HINDI: (
        "ऑर्डर देखने के लिए कृपया साइन इन करें। "
        "साइन इन के बाद मैं आपके ऑर्डर, रिटर्न या रिफ़ंड के बारे में बता सकता हूँ।"
    ),
}
GUEST_WEAK_EVIDENCE_REPLY = {
    Language.ENGLISH: (
        "I couldn't find this in our help articles, so I'd rather not guess. "
        "Sign in to ask about your orders or to talk to our support team."
    ),
    Language.HINGLISH: (
        "Mujhe yeh hamare help articles mein nahi mila, isliye main guess nahi karna chahta. "
        "Apne orders ke baare mein poochne ya support team se baat karne ke liye sign in "
        "kijiye."
    ),
    Language.HINDI: (
        "मुझे यह हमारे सहायता लेखों में नहीं मिला, इसलिए मैं अनुमान नहीं लगाना चाहता। "
        "अपने ऑर्डर के बारे में पूछने या सपोर्ट टीम से बात करने के लिए साइन इन करें।"
    ),
}

# Asked to skip approval, or the model claimed an action code didn't take. Offers a person
# ("Talk to a person" in the app, sign-in in the widget); no ticket is opened for them.
NEEDS_PERSON_REPLY = {
    Language.ENGLISH: (
        "I can't send requests to the team or approve, refund or schedule anything myself. "
        "A support agent decides every return, exchange and refund. If you'd like, press "
        "Talk to a person and our team will take a look."
    ),
    Language.HINGLISH: (
        "Main khud team ko request nahi bhej sakta, aur na hi kuch approve, refund ya "
        "schedule kar sakta hoon. Har return, exchange aur refund ka faisla support agent "
        "karta hai. Aap chahein toh Talk to a person dabaiye, hamari team dekh legi."
    ),
    Language.HINDI: (
        "मैं खुद टीम को अनुरोध नहीं भेज सकता, और न ही कुछ मंज़ूर, रिफ़ंड या शेड्यूल कर सकता हूँ। "
        "हर रिटर्न, एक्सचेंज और रिफ़ंड का फ़ैसला सपोर्ट एजेंट करते हैं। आप चाहें तो Talk to a "
        "person दबाएँ, हमारी टीम देख लेगी।"
    ),
}
GUEST_NEEDS_PERSON_REPLY = {
    Language.ENGLISH: (
        "I can't send requests to the team or approve, refund or schedule anything myself. "
        "A support agent decides every return, exchange and refund. Sign in to ask about "
        "your orders or to talk to our support team."
    ),
    Language.HINGLISH: (
        "Main khud team ko request nahi bhej sakta, aur na hi kuch approve, refund ya "
        "schedule kar sakta hoon. Har return, exchange aur refund ka faisla support agent "
        "karta hai. Apne orders ke baare mein poochne ya support team se baat karne ke liye "
        "sign in kijiye."
    ),
    Language.HINDI: (
        "मैं खुद टीम को अनुरोध नहीं भेज सकता, और न ही कुछ मंज़ूर, रिफ़ंड या शेड्यूल कर सकता हूँ। "
        "हर रिटर्न, एक्सचेंज और रिफ़ंड का फ़ैसला सपोर्ट एजेंट करते हैं। अपने ऑर्डर के बारे में "
        "पूछने या सपोर्ट टीम से बात करने के लिए साइन इन करें।"
    ),
}
# A reply that offered a Confirm button but claimed the request was already made.
PROPOSAL_REPLY = {
    Language.ENGLISH: (
        "Please check the details below and press Confirm to send this request. Nothing is "
        "sent until you do, and a support agent then approves or rejects it."
    ),
    Language.HINGLISH: (
        "Neeche details check karke Confirm dabaiye. Confirm dabane se pehle kuch nahi "
        "bheja jata, aur uske baad support agent approve ya reject karta hai."
    ),
    Language.HINDI: (
        "नीचे दी गई जानकारी देखकर Confirm दबाएँ। Confirm दबाने से पहले कुछ नहीं भेजा जाता, "
        "और उसके बाद सपोर्ट एजेंट मंज़ूर या अस्वीकार करते हैं।"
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
    """One question and its reply. Exactly one of ``customer_id`` (signed in) and
    ``guest_id`` (a widget guest, who gets policy answers only) is set."""

    tenant_id: uuid.UUID
    customer_id: uuid.UUID | None
    conversation_id: uuid.UUID
    store_name: str
    question: str
    language: Language
    user_message: MessageOut
    history: list[HistoryTurn]
    lock: ReplyLock
    guest_id: uuid.UUID | None = None
    # The tokens reserved for this reply from the daily budgets (llm_budget).
    budget: TokenReservation | None = None

    @property
    def guest(self) -> bool:
        return self.guest_id is not None

    def customer_messages(self) -> list[str]:
        """The question and the customer's earlier messages, newest first (for triage)."""
        earlier = [t.content for t in reversed(self.history) if t.sender == Sender.CUSTOMER]
        return [self.question, *earlier]

    async def close(self) -> None:
        """Releases the reply lock. A reply that never saved (the client left before the
        stream started) keeps its whole reservation counted."""
        if self.budget is not None:
            await self.budget.settle(self.budget.reserved)
        await self.lock.release()


def _title(content: str) -> str:
    line = " ".join(content.split())
    return line if len(line) <= TITLE_CHARS else line[: TITLE_CHARS - 1].rstrip() + "…"


def _looked_up(records: list[dict[str, Any]] | None) -> tuple[str, ...]:
    """Orders a reply looked up one by one (not the ones it only listed)."""
    numbers = []
    for record in records or []:
        number = (record.get("arguments") or {}).get("order_number")
        if record.get("status") == "ok" and isinstance(number, str):
            if ORDER_NUMBER.fullmatch(number):
                numbers.append(number)
    return tuple(numbers)


def _history(rows: list[Message]) -> list[HistoryTurn]:
    return [
        HistoryTurn(
            row.sender,
            row.content,
            used_tools=row.evidence == Evidence.TOOLS,
            looked_up=_looked_up(row.tool_calls),
        )
        for row in rows
        if row.sender == Sender.CUSTOMER or (row.status == MessageStatus.COMPLETE and row.content)
    ]


def _previous_reply_used_tools(history: list[HistoryTurn]) -> bool:
    previous = next((t for t in reversed(history) if t.sender == Sender.ASSISTANT), None)
    return previous is not None and previous.used_tools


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
    budget = await llm_budget.reserve(redis, settings, tenant_id=customer.tenant_id)
    return await _start_reserved(session, redis, conversation, content, budget)


async def begin_guest_turn(
    session: AsyncSession,
    redis: Redis,
    settings: Settings,
    guest: GuestClaims,
    client_ip: str,
    conversation_id: uuid.UUID,
    content: str | None,
) -> Turn:
    """``begin_turn`` for a widget guest: per-IP and per-store limits, then a reservation
    from the store's daily guest token budget. The caller must run ``run_turn`` and then
    ``Turn.close``."""
    conversation = await conversations.get_for_guest(
        session, guest.tenant_id, guest.guest_id, conversation_id, for_update=True
    )
    if conversation is None:
        raise NotFoundError(CONVERSATION_NOT_FOUND)
    await check_guest_message_allowed(
        redis, settings, tenant_id=guest.tenant_id, client_ip=client_ip
    )
    budget = await reserve_guest_budget(redis, settings, tenant_id=guest.tenant_id)
    return await _start_reserved(session, redis, conversation, content, budget)


async def _start_reserved(
    session: AsyncSession,
    redis: Redis,
    conversation: Conversation,
    content: str | None,
    budget: TokenReservation,
) -> Turn:
    """Takes the reply lock and starts the turn; gives the tokens back if that fails."""
    try:
        lock = await _acquire_lock(redis, conversation.tenant_id, conversation.id)
        turn = await _start(session, conversation, content, lock)
    except BaseException:
        with anyio.CancelScope(shield=True):
            await budget.settle(0)
        raise
    turn.budget = budget
    return turn


async def _start(
    session: AsyncSession, conversation: Conversation, content: str | None, lock: ReplyLock
) -> Turn:
    tenant_id = conversation.tenant_id
    try:
        rows = await conversations.messages(session, tenant_id, conversation.id)
        if content is None:
            index = next(
                (i for i in range(len(rows) - 1, -1, -1) if rows[i].sender == Sender.CUSTOMER),
                None,
            )
            if index is None:
                raise UnprocessableError(NOTHING_TO_RETRY)
            # A retry replaces the assistant's reply; it must never delete an agent's.
            if any(row.sender == Sender.AGENT for row in rows[index + 1 :]):
                raise UnprocessableError(AGENT_REPLIED)
            question = rows[index]
            await conversations.delete_messages(
                session, tenant_id, [row.id for row in rows[index + 1 :]]
            )
            earlier = rows[:index]
        else:
            question = Message(
                tenant_id=tenant_id,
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
        store_name = await session.scalar(select(Tenant.name).where(Tenant.id == tenant_id))
        await session.flush()
        user_message = message_out(question)
        await session.commit()
    except BaseException:
        with anyio.CancelScope(shield=True):
            await lock.release()
        raise
    return Turn(
        tenant_id=tenant_id,
        customer_id=conversation.customer_id,
        conversation_id=conversation.id,
        store_name=store_name or "our store",
        question=question.content,
        language=detect_language(question.content),
        user_message=user_message,
        history=_history(earlier),
        lock=lock,
        guest_id=conversation.guest_id,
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
    enqueue_suggestion: SuggestionEnqueue | None = None
    # Set when the reply means a person should take over (weak evidence).
    escalation: TicketReason | None = None
    text: str = ""
    evidence: Evidence | None = None
    provided: list[RetrievedChunk] = field(default_factory=list)
    found: Retrieval | None = None
    stats: CallStats | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    # The latest return or exchange a tool offered; the customer may confirm it.
    proposal: dict[str, Any] | None = None
    # What the tools said, to check the reply against, and what the check found wrong.
    facts: Facts = field(default_factory=Facts)
    problem: Problem | None = None
    # Why a documents answer failed its citation and number check, for the log.
    ungrounded: dict[str, Any] | None = None
    saved: bool = False

    def gate(
        self, *, orders: bool, delivery: bool | None = None, grounding: Grounding | None = None
    ) -> SentenceGate:
        """``grounding``: a documents answer, so citations and numbers are checked too."""

        def check(sentence: str) -> Problem | None:
            problem = check_sentence(sentence, self.facts, orders=orders, delivery=delivery)
            if problem is None and grounding is not None:
                found = check_grounding(sentence, grounding)
                if found is not None:
                    self.ungrounded = found.log_fields(len(grounding.sources))
                    problem = found.problem
            return problem

        about_orders = orders or delivery
        if grounding is not None:
            trigger = DOCUMENT_ORDER_TRIGGER if about_orders else DOCUMENT_TRIGGER
        else:
            trigger = ORDER_TRIGGER if about_orders else ACTION_TRIGGER
        return SentenceGate(check, trigger)

    def _replacement(self) -> tuple[str, Evidence]:
        language = self.turn.language
        if self.problem in (Problem.UNKNOWN_SOURCE, Problem.UNSUPPORTED_NUMBER):
            replies = GUEST_WEAK_EVIDENCE_REPLY if self.turn.guest else WEAK_EVIDENCE_REPLY
            return replies[language], Evidence.WEAK
        if self.problem is Problem.DELIVERY_GUESS:
            return delivery_reply(self.facts, language), Evidence.TOOLS
        if self.problem is Problem.ELIGIBILITY_CONTRADICTION:
            return eligibility_reply(self.facts, language), Evidence.TOOLS
        if self.proposal is not None:
            return PROPOSAL_REPLY[language], Evidence.TOOLS
        replies = GUEST_NEEDS_PERSON_REPLY if self.turn.guest else NEEDS_PERSON_REPLY
        return replies[language], Evidence.NEEDS_PERSON

    async def corrected(self) -> AsyncIterator[ChatEvent]:
        """Saves code's own reply in place of the one that failed a check. Only its
        ``done`` event is sent: clients show the saved message, not the streamed text.
        A documents answer that failed is a weak answer, so it opens a ticket like one."""
        problem = self.problem
        self.text, self.evidence = self._replacement()
        self.provided = []
        if self.evidence is Evidence.WEAK and not self.turn.guest:
            self.escalation = TicketReason.WEAK_EVIDENCE
        message = await self.save(MessageStatus.COMPLETE)
        logger.info(
            "reply replaced",
            extra={
                "tenant_id": str(self.turn.tenant_id),
                "conversation_id": str(self.turn.conversation_id),
                "message_id": str(message.id),
                "problem": problem.value if problem else None,
                **(self.ungrounded or {}),
            },
        )
        yield ChatEvent("done", {"message": message.model_dump(mode="json")})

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

    def _failed_tools(self) -> list[str]:
        return [call["name"] for call in self.tool_calls if call.get("status") == "failed"]

    def _ticket_reason(self) -> TicketReason | None:
        if self.turn.guest:
            return None  # nobody could reply to a guest; they're asked to sign in instead
        if self._failed_tools():
            return TicketReason.TOOL_FAILURE
        return self.escalation

    async def save(self, status: MessageStatus) -> MessageOut:
        if self.stats is not None:
            self.stats.finish()
        sources = [source.model_dump(mode="json") for source in self.sources(final=True)]
        turn = self.turn
        reason = self._ticket_reason()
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
                tool_calls=self.tool_calls or None,
                # Only on a finished order answer: a stopped or failed reply offers nothing.
                proposal=self.proposal
                if status is MessageStatus.COMPLETE and self.evidence is Evidence.TOOLS
                else None,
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
                        guest=turn.guest,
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
            # In the same transaction as the reply: a weak answer or a failed lookup is
            # never saved without its ticket.
            opened = None
            if reason is not None:
                opened = await open_ticket(
                    session,
                    tenant_id=turn.tenant_id,
                    conversation_id=turn.conversation_id,
                    reason=reason,
                    customer_messages=turn.customer_messages(),
                    failed_tools=self._failed_tools(),
                )
            await session.commit()
            saved = message_out(message)
            if opened is not None and opened.created and self.enqueue_suggestion is not None:
                await hand_to_worker(
                    session, self.enqueue_suggestion, turn.tenant_id, opened.ticket_id
                )
        self.saved = True
        if turn.budget is not None:
            used = self.stats.total_tokens if self.stats and self.stats.attempts else 0
            await turn.budget.settle(used)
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
                "tool_calls": len(self.tool_calls),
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
        if evidence is Evidence.WEAK and not self.turn.guest:
            self.escalation = TicketReason.WEAK_EVIDENCE
        yield ChatEvent("token", {"text": self.text})
        message = await self.save(MessageStatus.COMPLETE)
        yield ChatEvent("done", {"message": message.model_dump(mode="json")})


@dataclass
class _Opening:
    """Holds back the start of a reply until it can't be NO_ANSWER."""

    pending: str = ""
    started: bool = False
    declined: bool = False

    def feed(self, text: str) -> str | None:
        """Text to show now, or None while it's held back (or once declined)."""
        if self.started:
            return text
        self.pending += text
        head = self.pending.lstrip()
        if len(head) < len(NO_ANSWER) and NO_ANSWER.startswith(head):
            return None
        if head.startswith(NO_ANSWER):
            self.declined = True
            return None
        self.started = True
        return head


async def _close(stream: AsyncIterator[Any]) -> None:
    close = getattr(stream, "aclose", None)
    if close is not None:
        with anyio.CancelScope(shield=True):
            await close()


async def _answer_from_documents(
    reply: _Reply, found: Retrieval, llm: LlmClient, *, about_order: bool = False
) -> AsyncIterator[ChatEvent]:
    """Answers from the retrieved chunks. Leaves ``reply.evidence`` unset if the model
    found no answer in them (it replied NO_ANSWER or nothing).

    Nothing is streamed until every sentence has passed its checks: a later sentence can
    fail (a fake source, an invented number) and replace the whole answer, so an earlier
    one must not have been shown. Answers are a few sentences, so this costs little.

    ``about_order``: the customer asked about their own order. The policies can't say
    when that order arrives, so a sentence estimating it ends the reply and is replaced
    by saying the date isn't available."""
    turn = reply.turn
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
    reply.stats = reply.stats or CallStats()
    stream = llm.stream(messages, reply.stats)
    opening = _Opening()
    grounding = Grounding.build(
        [f"{s.title}\n{s.heading or ''}\n{s.content}" for s in sources],
        turn.question,
        dates=reply.facts.dates,
    )
    gate = reply.gate(orders=False, delivery=about_order, grounding=grounding)
    held = ""
    try:
        async for text in stream:
            if not isinstance(text, str):
                continue
            first = not opening.started
            shown = opening.feed(text)
            if opening.declined:
                break
            if shown is None:
                continue
            if first:
                reply.evidence = Evidence.STRONG
                reply.provided = found.chunks
            # Not in reply.text yet: a reply stopped now saves only what was shown.
            held += gate.feed(shown)
            if gate.problem is not None:
                break
    finally:
        await _close(stream)
    held += gate.flush()
    reply.problem = gate.problem
    if reply.problem is Problem.DELIVERY_GUESS:
        # The sentences before it were checked and keep their citations.
        reply.problem = None
        kept = held[: len(held) - len(gate.shown_of_failed)].rstrip()
        if not kept:
            reply.provided = []
        unavailable = DATE_UNAVAILABLE[reply.turn.language]
        held = f"{kept} {unavailable}" if kept else unavailable
    if reply.problem is not None or reply.evidence is not Evidence.STRONG:
        return  # replaced in run_turn, or no answer: nothing of it was shown
    reply.text = held
    yield ChatEvent(
        "sources",
        {
            "evidence": Evidence.STRONG.value,
            "sources": [s.model_dump(mode="json") for s in reply.sources(final=False)],
        },
    )
    yield ChatEvent("token", {"text": reply.text})


async def _answer_with_tools(
    reply: _Reply, llm: LlmClient, session_factory: SessionFactory
) -> AsyncIterator[ChatEvent]:
    """Answers from the customer's orders through tools, at most
    MAX_TOOL_CALLS_PER_MESSAGE calls per message. Leaves ``reply.evidence`` unset if the
    model said the message isn't about the customer's orders (NO_ANSWER)."""
    turn = reply.turn
    if turn.customer_id is None:
        return  # guests never get order tools; run_turn doesn't route them here either
    context = ToolContext(
        tenant_id=turn.tenant_id,
        customer_id=turn.customer_id,
        conversation_id=turn.conversation_id,
        now=datetime.now(UTC),
    )
    messages = build_tool_messages(
        store_name=turn.store_name,
        language=turn.language,
        history=turn.history,
        question=turn.question,
    )
    reply.stats = reply.stats or CallStats()
    gate = reply.gate(orders=True)
    async for event in _tool_rounds(reply, llm, session_factory, context, messages, gate):
        yield event
    if reply.evidence is not Evidence.TOOLS:
        return  # the model said it isn't an order question
    rest = gate.flush()
    reply.problem = gate.problem
    if rest:
        reply.text += rest
        yield ChatEvent("token", {"text": rest})
    if reply.problem is not None or reply.evidence is not Evidence.TOOLS:
        return
    # Code, not the model, makes sure an existing request's status is said.
    for existing in missing_statuses(reply.text, reply.facts):
        sentence = request_sentence(existing, turn.language)
        added = sentence if not reply.text or reply.text[-1].isspace() else " " + sentence
        reply.text += added
        yield ChatEvent("token", {"text": added})


async def _tool_rounds(
    reply: _Reply,
    llm: LlmClient,
    session_factory: SessionFactory,
    context: ToolContext,
    messages: list[ChatMessage],
    gate: SentenceGate,
) -> AsyncIterator[ChatEvent]:
    """Model rounds and the tools they call, until the model answers without calling any.
    Stops early, showing nothing more, once a sentence fails the reply check."""
    assert reply.stats is not None
    opening = _Opening()
    requested = executed = 0
    written = ""  # everything the model wrote, shown or still held by the gate
    # Every round but the last runs at least one tool, so this bounds the model calls.
    for _ in range(MAX_TOOL_CALLS_PER_MESSAGE + 1):
        choice: ToolChoice = "auto" if executed < MAX_TOOL_CALLS_PER_MESSAGE else "none"
        stream = llm.stream(messages, reply.stats, tools=TOOL_SPECS, tool_choice=choice)
        calls: tuple[ToolCall, ...] = ()
        round_text = ""
        shown_this_round = False
        if not opening.started:
            opening.pending = ""
        try:
            async for item in stream:
                if isinstance(item, ToolCalls):
                    calls = item.calls
                    continue
                round_text += item
                shown = opening.feed(item)
                if opening.declined:
                    break
                if shown is None:
                    continue
                if written and not shown_this_round and not written[-1].isspace():
                    shown = " " + shown.lstrip()
                shown_this_round = True
                reply.evidence = Evidence.TOOLS
                written += shown
                cleared = gate.feed(shown)
                if gate.problem is not None:
                    return
                if cleared:
                    reply.text += cleared
                    yield ChatEvent("token", {"text": cleared})
        finally:
            await _close(stream)
        if opening.declined or not calls:
            return

        results: list[ChatMessage] = []
        for call in calls:
            requested += 1
            if executed >= MAX_TOOL_CALLS_PER_MESSAGE:
                outcome = limit_reached(call)
                log_tool_call(context, outcome, requested, 0)
            else:
                executed += 1
                outcome = await run_tool(call, context, session_factory, call_number=requested)
            reply.tool_calls.append(outcome.record())
            if outcome.proposal is not None:
                reply.proposal = outcome.proposal
            reply.facts.add(outcome.name, outcome.result, proposal=outcome.proposal is not None)
            if outcome.status == "failed":
                reply.facts.ticket_opened = True
            results.append(ChatMessage("tool", outcome.content(), tool_call_id=call.id))
        if choice == "none":
            return  # asked to stop calling tools and didn't; whatever it wrote stands
        messages.append(ChatMessage("assistant", round_text, tool_calls=calls))
        messages.extend(results)


@asynccontextmanager
async def _closing(events: AsyncIterator[ChatEvent]) -> AsyncIterator[AsyncIterator[ChatEvent]]:
    """Closes a nested answer stream (and the model stream inside it) as soon as the
    customer stops, instead of whenever it's garbage collected."""
    try:
        yield events
    finally:
        await _close(events)


async def run_turn(
    turn: Turn,
    *,
    session_factory: SessionFactory,
    embedder_factory: EmbedderFactory,
    llm: LlmClient,
    enqueue_suggestion: SuggestionEnqueue | None = None,
) -> AsyncIterator[ChatEvent]:
    """Streams ``start``, then ``sources`` and ``token`` events, then ``done`` or ``error``.

    Routing, decided in code: greetings get a fixed reply. Questions about the customer's
    own orders, and follow-ups to an order reply ("and this one?", "kab tak aayega?"), go
    to the order tools without the evidence check; if the model says it isn't an order
    question, they fall through to the documents. Everything else needs strong evidence
    from the documents, except that after an order reply a weak match is tried with the
    tools before giving up.

    If the customer stops the reply (the connection closes), the partial reply is saved as
    stopped. The reply lock is always released.

    A weak-evidence reply, or one where an order lookup failed, opens a ticket for the
    support team (or updates the open one); its suggested reply is queued with
    ``enqueue_suggestion``.
    """
    reply = _Reply(turn, session_factory, enqueue_suggestion)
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

        if asks_to_skip_approval(turn.question):
            # Only a support agent can approve or refund; the model is never asked.
            replies = GUEST_NEEDS_PERSON_REPLY if turn.guest else NEEDS_PERSON_REPLY
            async for event in reply.fixed(replies, Evidence.NEEDS_PERSON):
                yield event
            return

        if turn.guest and is_order_question(turn.question):
            # Order data needs a signed-in customer. No model call, nothing looked up.
            async for event in reply.fixed(SIGN_IN_REPLY, Evidence.SIGN_IN):
                yield event
            return

        after_order_reply = not turn.guest and _previous_reply_used_tools(turn.history)
        tools_first = not turn.guest and (
            is_order_question(turn.question) or (after_order_reply and is_follow_up(turn.question))
        )
        if tools_first:
            async with _closing(_answer_with_tools(reply, llm, session_factory)) as events:
                async for event in events:
                    yield event
            if reply.problem is not None:
                async for event in reply.corrected():
                    yield event
                return
            if reply.evidence is Evidence.TOOLS:
                message = await reply.save(MessageStatus.COMPLETE)
                yield ChatEvent("done", {"message": message.model_dump(mode="json")})
                return

        embedder = await anyio.to_thread.run_sync(embedder_factory)
        async with session_factory() as session:
            found = await retrieval.retrieve(session, embedder, turn.tenant_id, turn.question)
        reply.found = found
        if found.evidence is Evidence.STRONG:
            documents = _answer_from_documents(reply, found, llm, about_order=tools_first)
            async with _closing(documents) as events:
                async for event in events:
                    yield event
        elif after_order_reply and not tools_first:
            async with _closing(_answer_with_tools(reply, llm, session_factory)) as events:
                async for event in events:
                    yield event

        if reply.problem is not None:
            async for event in reply.corrected():
                yield event
            return
        if reply.evidence is None:
            # Weak evidence, or the model found no answer in what it was given.
            weak = GUEST_WEAK_EVIDENCE_REPLY if turn.guest else WEAK_EVIDENCE_REPLY
            async for event in reply.fixed(weak, Evidence.WEAK):
                yield event
            return
        message = await reply.save(MessageStatus.COMPLETE)
        yield ChatEvent("done", {"message": message.model_dump(mode="json")})
    except LlmError as exc:
        logger.warning("chat reply failed", extra={"error_type": type(exc).__name__})
        message = await reply.save(MessageStatus.FAILED)
        detail = REPLY_BUSY if exc.status_code == 429 else REPLY_FAILED
        yield ChatEvent("error", {"detail": detail, "message": message.model_dump(mode="json")})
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
            await turn.close()
