"""Return and exchange eligibility. Code decides; the LLM only explains the decision.

How the 14 days are counted:
- Days are calendar days in India time (IST, UTC+05:30), where the store and its
  customers are. India has no daylight saving, so a fixed offset is exact.
- The delivery date (in IST) is day 0. Day 14 is the last day a return or exchange can
  be asked for, up to 23:59:59 IST. From 00:00 IST on day 15 the window is closed.
- Example: delivered 1 March at 23:30 IST, returnable until 15 March 23:59:59 IST.
  Delivered 1 March at 20:00 UTC (2 March 01:30 IST): day 0 is 2 March.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from typing import Literal

from app.core.order_status import OrderStatus

RETURN_WINDOW_DAYS = 14
STORE_TIMEZONE = timezone(timedelta(hours=5, minutes=30), "IST")
NON_RETURNABLE_CATEGORIES = frozenset({"innerwear"})

RequestKind = Literal["return", "exchange"]


class Reason(StrEnum):
    ELIGIBLE = "eligible"
    CANCELLED = "order_cancelled"
    NOT_DELIVERED = "not_delivered_yet"
    NON_RETURNABLE = "non_returnable_category"
    WINDOW_CLOSED = "return_window_closed"
    SIZE_NOT_OFFERED = "size_not_offered"
    SAME_SIZE = "same_size"
    SIZE_OUT_OF_STOCK = "size_out_of_stock"
    # Decided from the database, not by check_eligibility: the item already has a pending
    # or approved request (one active request per item).
    ALREADY_REQUESTED = "already_requested"


EXPLANATIONS = {
    Reason.ELIGIBLE: "Eligible. A support agent arranges the pickup; refunds need agent approval.",
    Reason.CANCELLED: "The order was cancelled, so there is nothing to return.",
    Reason.NOT_DELIVERED: "The order hasn't been delivered yet. Returns open on delivery.",
    Reason.NON_RETURNABLE: "Innerwear can't be returned or exchanged, for hygiene reasons.",
    Reason.WINDOW_CLOSED: "The 14-day return window after delivery has closed.",
    Reason.SIZE_NOT_OFFERED: "This product doesn't come in the requested size.",
    Reason.SAME_SIZE: "The requested size is the size already ordered.",
    Reason.SIZE_OUT_OF_STOCK: (
        "The requested size is out of stock, so an exchange isn't possible. "
        "The item can be returned for a refund instead."
    ),
    Reason.ALREADY_REQUESTED: "This item already has a request, so a new one can't be made.",
}


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason: Reason
    # Day 0 is the delivery date; None when the order hasn't been delivered.
    days_since_delivery: int | None = None
    last_return_date: date | None = None

    @property
    def explanation(self) -> str:
        return EXPLANATIONS[self.reason]


def store_date(moment: datetime) -> date:
    """The calendar date of an aware datetime in store time."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return moment.astimezone(STORE_TIMEZONE).date()


def last_return_date(delivered_at: datetime) -> date:
    return store_date(delivered_at) + timedelta(days=RETURN_WINDOW_DAYS)


def check_eligibility(
    *,
    kind: RequestKind,
    order_status: OrderStatus,
    delivered_at: datetime | None,
    category: str,
    now: datetime,
    current_size: str | None = None,
    new_size: str | None = None,
    stock_by_size: Mapping[str, int] | None = None,
    quantity: int = 1,
) -> Eligibility:
    """Decides one item. ``now`` is passed in so the result depends only on the arguments.

    For an exchange, ``new_size`` is the size wanted, ``stock_by_size`` the stock of
    every size of the same product (same colour) and ``quantity`` how many are swapped.
    For a request already made, ``now`` is when the customer asked.
    """
    today = store_date(now)
    if order_status is OrderStatus.CANCELLED:
        return Eligibility(False, Reason.CANCELLED)
    if order_status is not OrderStatus.DELIVERED or delivered_at is None:
        return Eligibility(False, Reason.NOT_DELIVERED)

    days = (today - store_date(delivered_at)).days
    last_day = last_return_date(delivered_at)

    def decided(eligible: bool, reason: Reason) -> Eligibility:
        return Eligibility(eligible, reason, days, last_day)

    if category.strip().lower() in NON_RETURNABLE_CATEGORIES:
        return decided(False, Reason.NON_RETURNABLE)
    if today > last_day:
        return decided(False, Reason.WINDOW_CLOSED)
    if kind == "exchange":
        stock = stock_by_size or {}
        if new_size is None or new_size not in stock:
            return decided(False, Reason.SIZE_NOT_OFFERED)
        if new_size == current_size:
            return decided(False, Reason.SAME_SIZE)
        if stock[new_size] < max(quantity, 1):
            return decided(False, Reason.SIZE_OUT_OF_STOCK)
    return decided(True, Reason.ELIGIBLE)
