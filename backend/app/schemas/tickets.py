import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.chat import MAX_MESSAGE_CHARS
from app.core.roles import Role
from app.core.text import reject_control_chars
from app.core.tickets import (
    SuggestionStatus,
    TicketCategory,
    TicketPriority,
    TicketReason,
    TicketStatus,
)
from app.schemas.chat import MessageOut

MAX_PAGE_SIZE = 50
DEFAULT_PAGE_SIZE = 20
MAX_OFFSET = 10_000

AssigneeFilter = Literal["any", "me", "unassigned"]


class StaffOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Role


class TicketSummary(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    conversation_title: str | None
    customer_email: str
    status: TicketStatus
    priority: TicketPriority
    category: TicketCategory
    reason: TicketReason
    assignee: StaffOut | None
    # The customer's latest message, shortened for the inbox row.
    preview: str | None
    suggestion_status: SuggestionStatus
    version: int
    created_at: datetime
    updated_at: datetime
    replied_at: datetime | None
    resolved_at: datetime | None


class TicketPage(BaseModel):
    items: list[TicketSummary]
    total: int
    limit: int
    offset: int


class TicketMessageOut(MessageOut):
    # Set on agent replies; null once the agent's account is deleted.
    author_email: str | None


class TicketDetail(TicketSummary):
    suggested_reply: str | None
    handoff_requested: bool
    resolved_by: StaffOut | None
    messages: list[TicketMessageOut]


class TicketUpdateIn(BaseModel):
    """Change one or more fields of an open ticket. ``version`` is the version the agent
    last saw; if someone changed the ticket since, the update is refused with 409."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    assigned_to: uuid.UUID | None = None
    priority: TicketPriority | None = None
    category: TicketCategory | None = None
    # Resolving is final: a customer who needs more help gets a new ticket.
    status: Literal[TicketStatus.RESOLVED] | None = None

    @model_validator(mode="after")
    def has_a_change(self) -> "TicketUpdateIn":
        changes = self.model_fields_set - {"version"}
        if not changes:
            raise ValueError("Nothing to change")
        for name in ("priority", "category", "status"):
            if name in changes and getattr(self, name) is None:
                raise ValueError(f"{name} can't be null")
        return self


class TicketReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)

    @field_validator("content")
    @classmethod
    def not_blank(cls, value: str) -> str:
        value = reject_control_chars(value).strip()
        if not value:
            raise ValueError("Write a reply first")
        return value
