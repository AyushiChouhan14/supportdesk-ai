import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.actions import MAX_DECISION_NOTE_CHARS, ActionStatus, ActionType
from app.core.roles import Role
from app.core.text import reject_control_chars

MAX_PAGE_SIZE = 50
DEFAULT_PAGE_SIZE = 20
MAX_OFFSET = 10_000


class ProposalOut(BaseModel):
    """What the customer is asked to confirm, as shown on the assistant's reply."""

    type: ActionType
    order_number: str
    item_number: int
    product_name: str
    size: str
    colour: str
    quantity: int
    new_size: str | None
    refund_paise: int | None
    last_return_date: date


class StoredProposal(ProposalOut):
    """The proposal as kept on the message. Built by code after an eligibility check;
    Confirm still re-reads the order item and re-decides."""

    order_item_id: uuid.UUID
    new_variant_id: uuid.UUID | None


class MessageActionOut(BaseModel):
    """The request a customer confirmed from a proposal, as shown under it."""

    id: uuid.UUID
    type: ActionType
    status: ActionStatus
    decision_note: str | None
    requested_at: datetime
    decided_at: datetime | None


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: uuid.UUID


class ActionOut(BaseModel):
    """A request as the customer sees it."""

    id: uuid.UUID
    type: ActionType
    status: ActionStatus
    message_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    order_number: str
    product_name: str
    size: str
    colour: str
    quantity: int
    new_size: str | None
    refund_paise: int | None
    requested_at: datetime
    decided_at: datetime | None
    decision_note: str | None


class ActorOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Role


class ActionSummary(ActionOut):
    """A request as agents see it in the queue."""

    customer_email: str
    order_status: str
    delivered_at: datetime | None
    last_return_date: date | None
    # The return window is judged on the day the customer asked, not the day of approval.
    within_window_when_requested: bool
    # Exchanges: stock of the new size right now.
    new_size_stock: int | None
    decided_by: ActorOut | None


class AuditEntryOut(BaseModel):
    action: str
    actor_email: str | None
    actor_role: Role
    created_at: datetime


class ActionDetail(ActionSummary):
    history: list[AuditEntryOut]


class ActionPage(BaseModel):
    items: list[ActionSummary]
    total: int
    limit: int
    offset: int


class RejectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(None, max_length=MAX_DECISION_NOTE_CHARS)

    @field_validator("note")
    @classmethod
    def blank_is_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return reject_control_chars(value).strip() or None
