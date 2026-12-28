from datetime import UTC, date, datetime, timedelta

import pytest

from app.core.order_status import OrderStatus
from app.core.returns import STORE_TIMEZONE, Reason, check_eligibility, last_return_date

IST = STORE_TIMEZONE
# Delivered 1 March 2026, 23:30 IST (18:00 UTC). Day 0 is 1 March; day 14 is 15 March.
DELIVERED = datetime(2026, 3, 1, 23, 30, tzinfo=IST)
STOCK = {"S": 2, "M": 0, "L": 5}


def decide(now: datetime, **overrides):
    arguments = {
        "kind": "return",
        "order_status": OrderStatus.DELIVERED,
        "delivered_at": DELIVERED,
        "category": "kurtas",
        "now": now,
    }
    return check_eligibility(**(arguments | overrides))


def test_day_14_is_the_last_eligible_day_until_midnight_ist() -> None:
    for now in (
        datetime(2026, 3, 15, 0, 0, tzinfo=IST),
        datetime(2026, 3, 15, 23, 59, 59, tzinfo=IST),
        # The same last instant written in UTC.
        datetime(2026, 3, 15, 18, 29, 59, tzinfo=UTC),
    ):
        result = decide(now)
        assert result.eligible and result.reason is Reason.ELIGIBLE
        assert result.days_since_delivery == 14
        assert result.last_return_date == date(2026, 3, 15)


def test_day_15_is_refused_from_midnight_ist() -> None:
    for now in (
        datetime(2026, 3, 16, 0, 0, tzinfo=IST),
        datetime(2026, 3, 15, 18, 30, tzinfo=UTC),  # 16 March 00:00 IST
    ):
        result = decide(now)
        assert not result.eligible and result.reason is Reason.WINDOW_CLOSED
        assert result.days_since_delivery == 15
        assert "14-day" in result.explanation


def test_delivery_day_counts_as_day_0() -> None:
    result = decide(DELIVERED + timedelta(minutes=5))
    assert result.eligible and result.days_since_delivery == 0


def test_days_follow_the_ist_calendar_not_the_utc_one() -> None:
    # 1 March 20:00 UTC is already 2 March 01:30 in India, so day 0 is 2 March.
    delivered = datetime(2026, 3, 1, 20, 0, tzinfo=UTC)
    assert last_return_date(delivered) == date(2026, 3, 16)
    on_16th = decide(datetime(2026, 3, 16, 12, 0, tzinfo=IST), delivered_at=delivered)
    assert on_16th.eligible and on_16th.days_since_delivery == 14
    on_17th = decide(datetime(2026, 3, 17, 0, 0, tzinfo=IST), delivered_at=delivered)
    assert on_17th.reason is Reason.WINDOW_CLOSED


@pytest.mark.parametrize("kind", ["return", "exchange"])
def test_innerwear_is_never_returnable_or_exchangeable(kind) -> None:
    result = decide(
        DELIVERED + timedelta(hours=1),
        kind=kind,
        category="Innerwear",
        current_size="S",
        new_size="L",
        stock_by_size=STOCK,
    )
    assert not result.eligible and result.reason is Reason.NON_RETURNABLE
    assert "hygiene" in result.explanation


def test_exchange_needs_the_new_size_in_stock() -> None:
    now = datetime(2026, 3, 5, 12, 0, tzinfo=IST)
    exchange = {"kind": "exchange", "current_size": "S", "stock_by_size": STOCK}
    out_of_stock = decide(now, new_size="M", **exchange)
    assert not out_of_stock.eligible and out_of_stock.reason is Reason.SIZE_OUT_OF_STOCK
    assert "returned for a refund instead" in out_of_stock.explanation

    in_stock = decide(now, new_size="L", **exchange)
    assert in_stock.eligible and in_stock.reason is Reason.ELIGIBLE
    assert decide(now, new_size="XXL", **exchange).reason is Reason.SIZE_NOT_OFFERED
    assert decide(now, new_size=None, **exchange).reason is Reason.SIZE_NOT_OFFERED
    assert decide(now, new_size="S", **exchange).reason is Reason.SAME_SIZE


def test_exchange_after_the_window_is_refused_even_when_in_stock() -> None:
    result = decide(
        datetime(2026, 3, 16, 9, 0, tzinfo=IST),
        kind="exchange",
        current_size="S",
        new_size="L",
        stock_by_size=STOCK,
    )
    assert result.reason is Reason.WINDOW_CLOSED


@pytest.mark.parametrize(
    "status", [OrderStatus.PLACED, OrderStatus.PACKED, OrderStatus.SHIPPED,
               OrderStatus.OUT_FOR_DELIVERY],
)  # fmt: skip
def test_undelivered_orders_cannot_be_returned(status) -> None:
    result = decide(datetime(2026, 3, 2, tzinfo=IST), order_status=status, delivered_at=None)
    assert not result.eligible and result.reason is Reason.NOT_DELIVERED
    assert result.last_return_date is None and result.days_since_delivery is None


def test_cancelled_orders_cannot_be_returned() -> None:
    result = decide(
        datetime(2026, 3, 2, tzinfo=IST), order_status=OrderStatus.CANCELLED, delivered_at=None
    )
    assert result.reason is Reason.CANCELLED


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        decide(datetime(2026, 3, 5, 12, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        decide(datetime(2026, 3, 5, tzinfo=IST), delivered_at=datetime(2026, 3, 1))
