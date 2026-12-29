"""Read-only aggregates for the admin dashboard. Every query filters by tenant and by a
half-open UTC range [start, end). Days are bucketed in store time (IST)."""

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Date, Float, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.actions import ActionStatus, ActionType
from app.core.chat import Sender
from app.models import ActionRequest, Conversation, Feedback, LlmUsage, Message, Ticket
from app.models.entities import LlmUsageKind

# The store's time zone (IST, UTC+05:30, no daylight saving), as Postgres names it.
STORE_TZ_NAME = "Asia/Kolkata"


@dataclass(frozen=True)
class Window:
    tenant_id: uuid.UUID
    start: datetime
    end: datetime

    def covers(self, column: Any) -> list[ColumnElement[bool]]:
        return [column >= self.start, column < self.end]


def _day(column: Any) -> ColumnElement[date]:
    return cast(func.timezone(STORE_TZ_NAME, column), Date)


def _percentile(fraction: float, column: Any) -> ColumnElement[float]:
    return func.percentile_cont(fraction).within_group(cast(column, Float))


def _questions(window: Window) -> list[ColumnElement[bool]]:
    return [
        Message.tenant_id == window.tenant_id,
        Message.sender == Sender.CUSTOMER.value,
        *window.covers(Message.created_at),
    ]


def _with_conversation() -> ColumnElement[bool]:
    return (Conversation.tenant_id == Message.tenant_id) & (
        Conversation.id == Message.conversation_id
    )


async def questions(session: AsyncSession, window: Window) -> tuple[int, int]:
    """(all questions, questions from widget guests)."""
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(Conversation.guest_id.is_not(None)),
            )
            .select_from(Message)
            .join(Conversation, _with_conversation())
            .where(*_questions(window), Conversation.tenant_id == window.tenant_id)
        )
    ).one()
    return int(row[0]), int(row[1])


async def questions_by_day(session: AsyncSession, window: Window) -> dict[date, tuple[int, int]]:
    day = _day(Message.created_at)
    rows = await session.execute(
        select(day, func.count(), func.count().filter(Conversation.guest_id.is_not(None)))
        .select_from(Message)
        .join(Conversation, _with_conversation())
        .where(*_questions(window), Conversation.tenant_id == window.tenant_id)
        .group_by(day)
    )
    return {row[0]: (int(row[1]), int(row[2])) for row in rows}


async def replies(session: AsyncSession, window: Window) -> list[tuple[str, str | None, int]]:
    """(status, evidence, count) for the assistant's replies."""
    rows = await session.execute(
        select(Message.status, Message.evidence, func.count())
        .where(
            Message.tenant_id == window.tenant_id,
            Message.sender == Sender.ASSISTANT.value,
            *window.covers(Message.created_at),
        )
        .group_by(Message.status, Message.evidence)
    )
    return [(row[0], row[1], int(row[2])) for row in rows]


async def escalation(session: AsyncSession, window: Window) -> tuple[int, int]:
    """(conversations with a question in the range, those of them with a ticket opened in
    the range)."""
    active = select(Message.conversation_id).where(*_questions(window)).distinct().subquery()
    escalated = (
        select(Ticket.conversation_id)
        .where(Ticket.tenant_id == window.tenant_id, *window.covers(Ticket.created_at))
        .distinct()
        .subquery()
    )
    row = (
        await session.execute(
            select(func.count(active.c.conversation_id), func.count(escalated.c.conversation_id))
            .select_from(active)
            .outerjoin(escalated, escalated.c.conversation_id == active.c.conversation_id)
        )
    ).one()
    return int(row[0]), int(row[1])


async def tickets_by_day(session: AsyncSession, window: Window) -> dict[date, int]:
    day = _day(Ticket.created_at)
    rows = await session.execute(
        select(day, func.count())
        .where(Ticket.tenant_id == window.tenant_id, *window.covers(Ticket.created_at))
        .group_by(day)
    )
    return {row[0]: int(row[1]) for row in rows}


def _finished_replies(window: Window) -> list[ColumnElement[bool]]:
    return [
        LlmUsage.tenant_id == window.tenant_id,
        LlmUsage.kind == LlmUsageKind.CHAT_REPLY.value,
        LlmUsage.status == "ok",
        *window.covers(LlmUsage.created_at),
    ]


async def latency(
    session: AsyncSession, window: Window
) -> tuple[int, float | None, float | None, float | None, float | None]:
    row = (
        await session.execute(
            select(
                func.count(),
                _percentile(0.5, LlmUsage.latency_ms),
                _percentile(0.95, LlmUsage.latency_ms),
                _percentile(0.5, LlmUsage.first_token_ms),
                _percentile(0.95, LlmUsage.first_token_ms),
            ).where(*_finished_replies(window))
        )
    ).one()
    return (int(row[0]), row[1], row[2], row[3], row[4])


async def latency_by_day(
    session: AsyncSession, window: Window
) -> dict[date, tuple[float | None, float | None]]:
    day = _day(LlmUsage.created_at)
    rows = await session.execute(
        select(day, _percentile(0.5, LlmUsage.latency_ms), _percentile(0.95, LlmUsage.latency_ms))
        .where(*_finished_replies(window))
        .group_by(day)
    )
    return {row[0]: (row[1], row[2]) for row in rows}


@dataclass(frozen=True)
class TokenTotals:
    prompt: int
    completion: int
    total: int
    chat_replies: int
    ticket_suggestions: int
    guest: int
    estimated_rows: int


def _usage(window: Window) -> list[ColumnElement[bool]]:
    return [LlmUsage.tenant_id == window.tenant_id, *window.covers(LlmUsage.created_at)]


async def tokens(session: AsyncSession, window: Window) -> TokenTotals:
    def total(where: ColumnElement[bool] | None = None, column: Any = LlmUsage.tokens) -> Any:
        summed = func.sum(column) if where is None else func.sum(column).filter(where)
        return func.coalesce(summed, 0)

    row = (
        await session.execute(
            select(
                total(column=LlmUsage.prompt_tokens),
                total(column=LlmUsage.completion_tokens),
                total(),
                total(LlmUsage.kind == LlmUsageKind.CHAT_REPLY.value),
                total(LlmUsage.kind == LlmUsageKind.TICKET_SUGGESTION.value),
                total(LlmUsage.guest.is_(True)),
                func.count().filter(LlmUsage.usage_reported.is_(False)),
            ).where(*_usage(window))
        )
    ).one()
    return TokenTotals(*(int(value) for value in row))


async def tokens_by_day(session: AsyncSession, window: Window) -> dict[date, int]:
    day = _day(LlmUsage.created_at)
    rows = await session.execute(
        select(day, func.sum(LlmUsage.tokens)).where(*_usage(window)).group_by(day)
    )
    return {row[0]: int(row[1] or 0) for row in rows}


async def guest_tokens(session: AsyncSession, window: Window) -> int:
    value = await session.scalar(
        select(func.coalesce(func.sum(LlmUsage.tokens), 0)).where(
            *_usage(window), LlmUsage.guest.is_(True)
        )
    )
    return int(value or 0)


async def all_tokens(session: AsyncSession, window: Window) -> int:
    value = await session.scalar(
        select(func.coalesce(func.sum(LlmUsage.tokens), 0)).where(*_usage(window))
    )
    return int(value or 0)


async def feedback(session: AsyncSession, window: Window) -> tuple[int, int]:
    row = (
        await session.execute(
            select(
                func.count().filter(Feedback.rating == 1),
                func.count().filter(Feedback.rating == -1),
            ).where(Feedback.tenant_id == window.tenant_id, *window.covers(Feedback.updated_at))
        )
    ).one()
    return int(row[0]), int(row[1])


async def requests(session: AsyncSession, window: Window) -> tuple[list[tuple[str, str, int]], int]:
    """((type, status, count) rows, approved refunds in paise)."""
    where = [
        ActionRequest.tenant_id == window.tenant_id,
        *window.covers(ActionRequest.requested_at),
    ]
    rows = await session.execute(
        select(ActionRequest.type, ActionRequest.status, func.count())
        .where(*where)
        .group_by(ActionRequest.type, ActionRequest.status)
    )
    refunds = await session.scalar(
        select(func.coalesce(func.sum(ActionRequest.refund_paise), 0)).where(
            *where,
            ActionRequest.type == ActionType.RETURN.value,
            ActionRequest.status == ActionStatus.APPROVED.value,
        )
    )
    return [(row[0], row[1], int(row[2])) for row in rows], int(refunds or 0)
