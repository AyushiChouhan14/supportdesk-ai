"""Public widget endpoints. Guests are anyone with the store's public widget key, so
everything here is limited per IP and per store, and guests get policy answers only."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response, status

from app.api.deps import (
    AppSettings,
    ClientIp,
    CurrentGuest,
    DbSession,
    EmbedderFactoryDep,
    Llm,
    RedisClient,
    SessionFactoryDep,
)
from app.api.routes.chat import STREAM_RESPONSES
from app.api.sse import EventStreamResponse
from app.schemas.chat import ConversationDetail, ConversationOut, SendMessageIn
from app.schemas.widget import (
    WIDGET_KEY_PATTERN,
    GuestSessionIn,
    GuestSessionOut,
    WidgetConfigOut,
)
from app.services import chat, conversations, widget


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/widget", tags=["widget"], dependencies=[Depends(_no_store)])

WidgetKey = Annotated[str, Path(pattern=WIDGET_KEY_PATTERN)]


@router.get("/config/{widget_key}", response_model=WidgetConfigOut)
async def get_config(widget_key: WidgetKey, session: DbSession) -> WidgetConfigOut:
    """The store's name and the origins allowed to show the widget. Public: the origins
    are in the widget page's Content-Security-Policy header anyway."""
    return await widget.get_config(session, widget_key)


@router.post("/sessions", response_model=GuestSessionOut, status_code=status.HTTP_201_CREATED)
async def start_session(
    body: GuestSessionIn,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    client_ip: ClientIp,
) -> GuestSessionOut:
    return await widget.start_session(
        session, redis, settings, widget_key=body.widget_key, client_ip=client_ip
    )


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def start_conversation(
    guest: CurrentGuest, session: DbSession, response: Response
) -> ConversationOut:
    conversation, created = await conversations.start_guest_conversation(session, guest)
    if not created:
        response.status_code = status.HTTP_200_OK
    return conversation


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: uuid.UUID, guest: CurrentGuest, session: DbSession
) -> ConversationDetail:
    return await conversations.get_guest_conversation(session, guest, conversation_id)


async def _stream(
    conversation_id: uuid.UUID,
    content: str | None,
    guest: CurrentGuest,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    client_ip: ClientIp,
    session_factory: SessionFactoryDep,
    embedder_factory: EmbedderFactoryDep,
    llm: Llm,
) -> EventStreamResponse:
    turn = await chat.begin_guest_turn(
        session, redis, settings, guest, client_ip, conversation_id, content
    )
    events = chat.run_turn(
        turn, session_factory=session_factory, embedder_factory=embedder_factory, llm=llm
    )
    return EventStreamResponse(events, on_close=turn.close)


@router.post("/conversations/{conversation_id}/messages", responses=STREAM_RESPONSES)
async def send_message(
    conversation_id: uuid.UUID,
    body: SendMessageIn,
    guest: CurrentGuest,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    client_ip: ClientIp,
    session_factory: SessionFactoryDep,
    embedder_factory: EmbedderFactoryDep,
    llm: Llm,
) -> EventStreamResponse:
    return await _stream(
        conversation_id, body.content, guest, session, redis, settings, client_ip,
        session_factory, embedder_factory, llm,
    )  # fmt: skip


@router.post("/conversations/{conversation_id}/retry", responses=STREAM_RESPONSES)
async def retry_reply(
    conversation_id: uuid.UUID,
    guest: CurrentGuest,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
    client_ip: ClientIp,
    session_factory: SessionFactoryDep,
    embedder_factory: EmbedderFactoryDep,
    llm: Llm,
) -> EventStreamResponse:
    return await _stream(
        conversation_id, None, guest, session, redis, settings, client_ip,
        session_factory, embedder_factory, llm,
    )  # fmt: skip
