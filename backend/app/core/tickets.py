"""Ticket values and triage. Category and priority are decided here, in code, from the
reason the ticket was opened and the customer's words: never by the LLM, so a message
like "mark this URGENT" can't move a ticket up the queue."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


class TicketStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class TicketPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


PRIORITY_RANK = {
    TicketPriority.LOW: 0,
    TicketPriority.NORMAL: 1,
    TicketPriority.HIGH: 2,
    TicketPriority.URGENT: 3,
}


class TicketCategory(StrEnum):
    REFUND = "refund"
    RETURN_EXCHANGE = "return_exchange"
    DELIVERY = "delivery"
    PAYMENT = "payment"
    ORDER_STATUS = "order_status"
    SIZING = "sizing"
    OTHER = "other"


class TicketReason(StrEnum):
    CUSTOMER_REQUEST = "customer_request"
    WEAK_EVIDENCE = "weak_evidence"
    TOOL_FAILURE = "tool_failure"


# When a second trigger hits a conversation that already has an open ticket, the ticket
# keeps the most pressing reason.
REASON_RANK = {
    TicketReason.WEAK_EVIDENCE: 0,
    TicketReason.TOOL_FAILURE: 1,
    TicketReason.CUSTOMER_REQUEST: 2,
}


class SuggestionStatus(StrEnum):
    NONE = "none"
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


BASE_PRIORITY = {
    TicketReason.WEAK_EVIDENCE: TicketPriority.LOW,
    TicketReason.CUSTOMER_REQUEST: TicketPriority.NORMAL,
    TicketReason.TOOL_FAILURE: TicketPriority.HIGH,
}
# Money and missing parcels go one step up the queue.
PRESSING_CATEGORIES = {TicketCategory.REFUND, TicketCategory.DELIVERY}

# Checked in this order; the first category whose pattern matches the newest customer
# message wins, then the one before it, and so on. Devanagari has no reliable \b, so
# Hindi words are matched as plain substrings.
_CATEGORY_PATTERNS: tuple[tuple[TicketCategory, re.Pattern[str]], ...] = (
    (
        TicketCategory.REFUND,
        re.compile(r"\brefund|\bmoney back\b|\bpaise? wap[ai]s|\bpaisa wap[ai]s|रिफंड|पैसे वापस"),
    ),
    (
        TicketCategory.RETURN_EXCHANGE,
        re.compile(r"\breturn|\bexchange|\breplace|\bwap[ai]s\b|\bvapas\b|\bbadal|लौटा|वापस|बदल"),
    ),
    (
        TicketCategory.DELIVERY,
        re.compile(
            r"\bnot (?:yet )?(?:arrived|received|delivered)|\bhasn'?t (?:arrived|come)"
            r"|\bnever (?:arrived|came)|\bmissing\b|\bdelay|\blate\b|\bcourier"
            r"|(?<!cash on )\bdelivery|\bshipping|\bparcel|\bnahi?n? (?:aaya|aya|mila)"
            r"|नहीं (?:आया|मिला)|पार्सल|डिलीवरी"
        ),
    ),
    (
        TicketCategory.PAYMENT,
        re.compile(
            r"\bpayment|\bpaid\b|\bcharged|\bupi\b|\bcard\b|\bcod\b|\bcash on delivery|भुगतान"
        ),
    ),
    (
        TicketCategory.ORDER_STATUS,
        re.compile(r"\border|\btrack|\bstatus\b|\bkahan\b|\bwhere\b|\bkab\b|ऑर्डर|कहाँ|कहां"),
    ),
    (TicketCategory.SIZING, re.compile(r"\bsize|\bfit\b|\bfitting|\bnaap|साइज़|साइज")),
)

# A failed tool says what the customer was trying to do when their words don't.
_TOOL_CATEGORY = {
    "check_return_eligibility": TicketCategory.RETURN_EXCHANGE,
    "get_order_status": TicketCategory.ORDER_STATUS,
    "list_my_orders": TicketCategory.ORDER_STATUS,
}

TRIAGE_MESSAGES = 3


@dataclass(frozen=True)
class Triage:
    category: TicketCategory
    priority: TicketPriority


def categorize(
    customer_messages: Sequence[str], failed_tools: Sequence[str] = ()
) -> TicketCategory:
    """``customer_messages`` newest first; only the first few are read."""
    for text in customer_messages[:TRIAGE_MESSAGES]:
        lowered = text.lower()
        for category, pattern in _CATEGORY_PATTERNS:
            if pattern.search(lowered):
                return category
    for tool in failed_tools:
        if tool in _TOOL_CATEGORY:
            return _TOOL_CATEGORY[tool]
    return TicketCategory.OTHER


def bump(priority: TicketPriority) -> TicketPriority:
    order = sorted(PRIORITY_RANK, key=PRIORITY_RANK.__getitem__)
    return order[min(PRIORITY_RANK[priority] + 1, len(order) - 1)]


def triage(
    reason: TicketReason,
    customer_messages: Sequence[str],
    failed_tools: Sequence[str] = (),
) -> Triage:
    category = categorize(customer_messages, failed_tools)
    priority = BASE_PRIORITY[reason]
    if category in PRESSING_CATEGORIES:
        priority = bump(priority)
    return Triage(category, priority)


def higher_priority(a: TicketPriority, b: TicketPriority) -> TicketPriority:
    return a if PRIORITY_RANK[a] >= PRIORITY_RANK[b] else b


def stronger_reason(a: TicketReason, b: TicketReason) -> TicketReason:
    return a if REASON_RANK[a] >= REASON_RANK[b] else b
