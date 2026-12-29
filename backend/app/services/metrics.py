"""The admin dashboard: what customers asked, how it went, and what it cost.

Everything comes from stored rows for the admin's own store. Dates are store days (IST),
both ends included. Cost is an estimate from the configured prices per million tokens.
"""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.actions import ActionStatus, ActionType
from app.core.chat import Evidence, MessageStatus
from app.core.config import Settings
from app.core.errors import UnprocessableError
from app.core.returns import STORE_TIMEZONE, store_date
from app.models import User
from app.repositories import metrics as repo
from app.schemas.metrics import (
    DEFAULT_RANGE_DAYS,
    MAX_RANGE_DAYS,
    CostOut,
    DayOut,
    EscalationOut,
    FeedbackOut,
    GuestBudgetOut,
    LatencyOut,
    LlmBudgetOut,
    MetricsOut,
    OutcomeCounts,
    QuestionsOut,
    RepliesOut,
    RequestsOut,
    TokensOut,
)

START_AFTER_END = "The start date must be on or before the end date"
RANGE_TOO_LONG = f"Choose a range of at most {MAX_RANGE_DAYS} days"


def _utc_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=STORE_TIMEZONE).astimezone(UTC)


def resolve_range(start: date | None, end: date | None, now: datetime) -> tuple[date, date]:
    """Defaults to the last 30 days, today included."""
    end = end or store_date(now)
    start = start or end - timedelta(days=DEFAULT_RANGE_DAYS - 1)
    if start > end:
        raise UnprocessableError(START_AFTER_END)
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise UnprocessableError(RANGE_TOO_LONG)
    return start, end


def _ms(value: float | None) -> int | None:
    return None if value is None else round(value)


def _ratio(part: int, whole: int) -> float | None:
    return None if whole == 0 else round(part / whole, 4)


def _cost(settings: Settings, prompt: int, completion: int) -> int | None:
    input_price = settings.llm_input_price_paise_per_million
    output_price = settings.llm_output_price_paise_per_million
    if input_price is None or output_price is None:
        return None
    return round((prompt * input_price + completion * output_price) / 1_000_000)


def _replies(rows: list[tuple[str, str | None, int]]) -> RepliesOut:
    counts = dict.fromkeys(RepliesOut.model_fields, 0)
    for status, evidence, count in rows:
        if status == MessageStatus.FAILED:
            counts["failed"] += count
        elif status == MessageStatus.STOPPED:
            counts["stopped"] += count
        elif evidence == Evidence.STRONG:
            counts["documents"] += count
        elif evidence == Evidence.TOOLS:
            counts["order_tools"] += count
        elif evidence == Evidence.WEAK:
            counts["not_found"] += count
        elif evidence == Evidence.SIGN_IN:
            counts["sign_in"] += count
        elif evidence == Evidence.NEEDS_PERSON:
            counts["needs_person"] += count
        elif evidence == Evidence.NONE:
            counts["small_talk"] += count
    return RepliesOut(**counts)


def _requests(rows: list[tuple[str, str, int]], refunds: int) -> RequestsOut:
    by_type = {ActionType.RETURN.value: OutcomeCounts(), ActionType.EXCHANGE.value: OutcomeCounts()}
    for kind, status, count in rows:
        if kind in by_type and status in {s.value for s in ActionStatus}:
            setattr(by_type[kind], status, count)
    return RequestsOut(
        returns=by_type[ActionType.RETURN.value],
        exchanges=by_type[ActionType.EXCHANGE.value],
        refunds_paise=refunds,
    )


async def get_metrics(
    session: AsyncSession,
    settings: Settings,
    admin: User,
    start: date | None,
    end: date | None,
    now: datetime | None = None,
) -> MetricsOut:
    now = now or datetime.now(UTC)
    first, last = resolve_range(start, end, now)
    window = repo.Window(admin.tenant_id, _utc_midnight(first), _utc_midnight(last + timedelta(1)))
    today = store_date(now)
    today_window = repo.Window(
        admin.tenant_id, _utc_midnight(today), _utc_midnight(today + timedelta(1))
    )

    total_questions, guest_questions = await repo.questions(session, window)
    conversations, escalated = await repo.escalation(session, window)
    replies, p50, p95, first_p50, first_p95 = await repo.latency(session, window)
    tokens = await repo.tokens(session, window)
    up, down = await repo.feedback(session, window)
    request_rows, refunds = await repo.requests(session, window)

    questions_daily = await repo.questions_by_day(session, window)
    tickets_daily = await repo.tickets_by_day(session, window)
    tokens_daily = await repo.tokens_by_day(session, window)
    latency_daily = await repo.latency_by_day(session, window)
    daily = []
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        asked, asked_by_guests = questions_daily.get(day, (0, 0))
        day_p50, day_p95 = latency_daily.get(day, (None, None))
        daily.append(
            DayOut(
                date=day,
                questions=asked,
                guest_questions=asked_by_guests,
                escalations=tickets_daily.get(day, 0),
                tokens=tokens_daily.get(day, 0),
                p50_ms=_ms(day_p50),
                p95_ms=_ms(day_p95),
            )
        )

    return MetricsOut(
        start=first,
        end=last,
        questions=QuestionsOut(
            total=total_questions,
            signed_in=total_questions - guest_questions,
            guest=guest_questions,
        ),
        replies=_replies(await repo.replies(session, window)),
        escalation=EscalationOut(
            conversations=conversations, escalated=escalated, rate=_ratio(escalated, conversations)
        ),
        latency=LatencyOut(
            replies=replies,
            p50_ms=_ms(p50),
            p95_ms=_ms(p95),
            first_token_p50_ms=_ms(first_p50),
            first_token_p95_ms=_ms(first_p95),
        ),
        tokens=TokensOut(
            prompt=tokens.prompt,
            completion=tokens.completion,
            total=tokens.total,
            chat_replies=tokens.chat_replies,
            ticket_suggestions=tokens.ticket_suggestions,
            guest=tokens.guest,
            estimated_rows=tokens.estimated_rows,
        ),
        cost=CostOut(
            estimated_paise=_cost(settings, tokens.prompt, tokens.completion),
            input_price_paise_per_million=settings.llm_input_price_paise_per_million,
            output_price_paise_per_million=settings.llm_output_price_paise_per_million,
        ),
        feedback=FeedbackOut(up=up, down=down, satisfaction=_ratio(up, up + down)),
        requests=_requests(request_rows, refunds),
        guest_budget=GuestBudgetOut(
            daily_tokens=settings.widget_guest_daily_token_budget,
            used_today=await repo.guest_tokens(session, today_window),
        ),
        llm_budget=LlmBudgetOut(
            daily_tokens=settings.llm_daily_token_budget_per_store,
            used_today=await repo.all_tokens(session, today_window),
        ),
        daily=daily,
    )
