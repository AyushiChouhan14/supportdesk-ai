from datetime import date

from pydantic import BaseModel

MAX_RANGE_DAYS = 92
DEFAULT_RANGE_DAYS = 30


class QuestionsOut(BaseModel):
    total: int
    signed_in: int
    guest: int


class RepliesOut(BaseModel):
    """How the assistant's replies were answered (finished replies by evidence)."""

    documents: int
    order_tools: int
    not_found: int
    sign_in: int
    # Asked to skip approval, or the model claimed an action: offered a person instead.
    needs_person: int
    small_talk: int
    failed: int
    stopped: int


class EscalationOut(BaseModel):
    """Of the conversations with a question in the range, how many got a ticket in it."""

    conversations: int
    escalated: int
    rate: float | None


class LatencyOut(BaseModel):
    """Finished chat replies: the whole reply, and the wait for its first word."""

    replies: int
    p50_ms: int | None
    p95_ms: int | None
    first_token_p50_ms: int | None
    first_token_p95_ms: int | None


class TokensOut(BaseModel):
    prompt: int
    completion: int
    total: int
    chat_replies: int
    ticket_suggestions: int
    guest: int
    # Rows whose counts were estimated because the provider sent no usage.
    estimated_rows: int


class CostOut(BaseModel):
    """From the configured prices; None when they aren't set."""

    estimated_paise: int | None
    input_price_paise_per_million: int | None
    output_price_paise_per_million: int | None


class FeedbackOut(BaseModel):
    up: int
    down: int
    satisfaction: float | None


class OutcomeCounts(BaseModel):
    pending: int = 0
    approved: int = 0
    rejected: int = 0


class RequestsOut(BaseModel):
    """Return and exchange requests made in the range, by their current status."""

    returns: OutcomeCounts
    exchanges: OutcomeCounts
    # Approved returns: simulated, no money moves.
    refunds_paise: int


class GuestBudgetOut(BaseModel):
    daily_tokens: int
    used_today: int


class LlmBudgetOut(BaseModel):
    # The store's daily LLM token budget (LLM_DAILY_TOKEN_BUDGET_PER_STORE); None: no limit.
    daily_tokens: int | None
    used_today: int


class DayOut(BaseModel):
    date: date
    questions: int
    guest_questions: int
    # Tickets opened that day, for any conversation.
    escalations: int
    tokens: int
    p50_ms: int | None
    p95_ms: int | None


class MetricsOut(BaseModel):
    start: date
    end: date
    questions: QuestionsOut
    replies: RepliesOut
    escalation: EscalationOut
    latency: LatencyOut
    tokens: TokensOut
    cost: CostOut
    feedback: FeedbackOut
    requests: RequestsOut
    guest_budget: GuestBudgetOut
    llm_budget: LlmBudgetOut
    daily: list[DayOut]
