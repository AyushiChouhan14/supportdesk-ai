import uuid

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import (
    AppSettings,
    CustomerUser,
    DbSession,
    EmbedderFactoryDep,
    Llm,
    RedisClient,
    SessionFactoryDep,
    SuggestionEnqueuer,
)
from app.api.sse import EventStreamResponse
from app.schemas.chat import (
    ConversationDetail,
    ConversationOut,
    FeedbackIn,
    FeedbackOut,
    SendMessageIn,
)
from app.services import chat, conversations


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(tags=["chat"], dependencies=[Depends(_no_store)])

_STREAM_RESPONSES = {
    200: {
        "description": (
            "Server-sent events: `start` (the saved question), `sources` (before the first "
            "token of a sourced answer), `token` (text to append), then `done` with the saved "
            "reply or `error`."
        ),
        "content": {"text/event-stream": {}},
    }
}


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def start_conversation(
    customer: CustomerUser, session: DbSession, response: Response
) -> ConversationOut:
    conversation, created = await conversations.start_conversation(session, customer)
    if not created:
        response.status_code = status.HTTP_200_OK
    return conversation


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(customer: CustomerUser, session: DbSession) -> list[ConversationOut]:
    return await conversations.list_conversations(session, customer)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID, customer: CustomerUser, session: DbSession
) -> ConversationDetail:
    return await conversations.get_conversation(session, customer, conversation_id)


async def _stream(
    conversation_id: uuid.UUID,
    content: str | None,
    customer: CustomerUser,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    session_factory: SessionFactoryDep,
    embedder_factory: EmbedderFactoryDep,
    llm: Llm,
    enqueue_suggestion: SuggestionEnqueuer,
) -> EventStreamResponse:
    turn = await chat.begin_turn(session, redis, settings, customer, conversation_id, content)
    events = chat.run_turn(
        turn,
        session_factory=session_factory,
        embedder_factory=embedder_factory,
        llm=llm,
        enqueue_suggestion=enqueue_suggestion,
    )
    return EventStreamResponse(events, on_close=turn.lock.release)


@router.post("/conversations/{conversation_id}/messages", responses=_STREAM_RESPONSES)
async def send_message(
    conversation_id: uuid.UUID,
    body: SendMessageIn,
    customer: CustomerUser,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    session_factory: SessionFactoryDep,
    embedder_factory: EmbedderFactoryDep,
    llm: Llm,
    enqueue_suggestion: SuggestionEnqueuer,
) -> EventStreamResponse:
    return await _stream(
        conversation_id, body.content, customer, session, redis, settings,
        session_factory, embedder_factory, llm, enqueue_suggestion,
    )  # fmt: skip


@router.post("/conversations/{conversation_id}/retry", responses=_STREAM_RESPONSES)
async def retry_reply(
    conversation_id: uuid.UUID,
    customer: CustomerUser,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    session_factory: SessionFactoryDep,
    embedder_factory: EmbedderFactoryDep,
    llm: Llm,
    enqueue_suggestion: SuggestionEnqueuer,
) -> EventStreamResponse:
    """Replaces the latest reply (finished, stopped or failed) with a new one."""
    return await _stream(
        conversation_id, None, customer, session, redis, settings,
        session_factory, embedder_factory, llm, enqueue_suggestion,
    )  # fmt: skip


@router.post("/conversations/{conversation_id}/handoff", response_model=ConversationOut)
async def request_handoff(
    conversation_id: uuid.UUID,
    customer: CustomerUser,
    session: DbSession,
    enqueue_suggestion: SuggestionEnqueuer,
) -> ConversationOut:
    """Asks for a person: opens a ticket for the support team (or reuses the open one)."""
    return await conversations.request_handoff(
        session, enqueue_suggestion, customer, conversation_id
    )


@router.put("/messages/{message_id}/feedback", response_model=FeedbackOut)
async def set_feedback(
    message_id: uuid.UUID, body: FeedbackIn, customer: CustomerUser, session: DbSession
) -> FeedbackOut:
    return await conversations.set_feedback(session, customer, message_id, body.rating)


@router.delete("/messages/{message_id}/feedback", status_code=204)
async def clear_feedback(
    message_id: uuid.UUID, customer: CustomerUser, session: DbSession
) -> Response:
    await conversations.clear_feedback(session, customer, message_id)
    return Response(status_code=204)
