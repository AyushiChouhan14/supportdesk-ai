import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.core.chat import (
    MAX_MESSAGE_CHARS,
    ConversationStatus,
    Evidence,
    Language,
    MessageStatus,
    Rating,
    Sender,
)


class SourceOut(BaseModel):
    number: int
    document_id: uuid.UUID
    chunk_id: uuid.UUID
    title: str
    heading: str | None
    page: int | None
    excerpt: str
    cited: bool


class MessageOut(BaseModel):
    id: uuid.UUID
    sender: Sender
    content: str
    status: MessageStatus
    evidence: Evidence | None
    language: Language | None
    sources: list[SourceOut]
    rating: Rating | None
    created_at: datetime


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str | None
    status: ConversationStatus
    handoff_requested_at: datetime | None
    # A support agent will follow up here; the page polls for their reply meanwhile.
    ticket_open: bool
    created_at: datetime
    updated_at: datetime


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class SendMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)

    @field_validator("content")
    @classmethod
    def not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Type a message first")
        return value


class FeedbackIn(BaseModel):
    rating: Rating


class FeedbackOut(BaseModel):
    message_id: uuid.UUID
    rating: Rating
