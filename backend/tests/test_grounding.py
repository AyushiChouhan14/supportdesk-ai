"""The citation and number check on documents answers (app.services.grounding)."""

from datetime import date, datetime

import pytest

from app.core.returns import STORE_TIMEZONE, last_return_date
from app.services.grounding import (
    DOCUMENT_TRIGGER,
    Grounding,
    check_grounding,
    citations,
    numbers,
)
from app.services.reply_guard import Problem, SentenceGate, split_sentences

SOURCES = [
    "Return and exchange policy\nReturn window\nYou can return an item within 14 days of "
    "delivery. The delivery day is day 0, and day 14 is the last day, until 11:59 pm IST.",
    "Refund policy\nHow long it takes\nAfter an agent approves a refund, it is sent to your "
    "original payment method. Banks take 5 to 7 business days to show it.",
    "Shipping policy\nCharges\nShipping is free on orders of ₹999 or more; below that it "
    "costs ₹79. The sale ends on 31 December 2026.",
    "Size guide\nKurtas\nM: chest 38-40 inches. L: chest 40-42 inches.",
]


def problems(reply: str, question: str = "How does this work?") -> list[Problem]:
    """Checks a reply sentence by sentence, the way the streaming gate does."""
    grounding = Grounding.build(SOURCES, question)
    found = [check_grounding(sentence, grounding) for sentence in split_sentences(reply)]
    return [f.problem for f in found if f is not None]


@pytest.mark.parametrize(
    "reply",
    [
        "Refunds take 5-7 business days to show in your bank [2].",
        "Refunds take 5–7 business days [2].",
        "Banks take five to seven business days [2].",
        "रिफंड दिखने में ५ से ७ कार्यदिवस लगते हैं [2]।",
        "रिफंड दिखने में पाँच से सात कार्यदिवस लगते हैं [2]।",
        "Refund aane mein paanch se saat din lagte hain [2].",
        "You have two weeks from delivery to return it [1].",
        "आप चौदह दिनों के भीतर सामान लौटा सकते हैं [1]।",
        "आप १४ दिनों के भीतर सामान लौटा सकते हैं, रात 11:59 बजे तक [1]।",
        "Aap 14 din ke andar return kar sakte hain, raat 11:59 pm tak [1].",
        "Shipping is free on orders of Rs. 999 or more [3].",
        "Shipping is free on orders of ₹999.00 or more, otherwise it's INR 79 [3].",
        "Orders of 999 rupees or more ship free [3].",
        "The sale ends on 31/12/2026 [3].",
        "The sale ends on 2026-12-31.",
        "Innerwear can't be returned [1][2].",
        "Innerwear can't be returned [1, 2].",
        "Innerwear can't be returned [1-2].",
        "To return it:\n1. Pack the item.\n2. Request a pickup from your orders page [1].",
        "Steps: 1. Pack the item. 2. Keep the tags on [1].",
        "An M kurta fits a 38-40 inch chest [4].",
        "This one is eligible, and do keep the tags on [1].",
        "Aap ek baar Talk to a person dabaiye, team madad karegi.",
        "You can return an item within 14 days of delivery.",  # uncited: any source
        "Day 0 is the delivery day [1].",
    ],
)
def test_valid_answers_pass(reply: str) -> None:
    assert problems(reply) == []


def test_numbers_repeated_from_the_question_pass() -> None:
    question = "I got DRP-10001 twenty days ago and paid ₹1,499. Can I still return it?"
    reply = (
        "Your order DRP-10001 arrived 20 days ago, so the 14-day return window has closed "
        "and the ₹1499 can't be refunded through a return [1]."
    )
    assert problems(reply, question) == []


@pytest.mark.parametrize(
    "reply",
    [
        "Yes, innerwear can be returned, and you have up to 90 days to do so [9].",
        "Innerwear can be returned [0].",
        "See the festive note [5].",
        "Returns are open for 90 days 【7†source】.",
        "Returns are allowed [1-7].",
    ],
)
def test_citing_a_source_that_was_not_sent_fails(reply: str) -> None:
    assert problems(reply) == [Problem.UNKNOWN_SOURCE]


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("You can return it within 30 days [1].", "number_not_in_cited_sources"),
        # 5 to 7 is in source 2, not in the source cited.
        ("Refunds take 5-7 business days [1].", "number_not_in_cited_sources"),
        ("आप तीस दिनों में सामान लौटा सकते हैं [1]।", "number_not_in_cited_sources"),
        ("आप ३० दिनों में सामान लौटा सकते हैं [1]।", "number_not_in_cited_sources"),
        ("Refund do din mein aa jayega [2].", "number_not_in_cited_sources"),
        ("Shipping is free on orders above ₹1,999 [3].", "number_not_in_cited_sources"),
        ("The sale ends on 30/11/2026 [3].", "number_not_in_cited_sources"),
        ("Refunds take 10 business days.", "number_not_in_sources"),
        ("Exchanges are free for twenty-one days.", "number_not_in_sources"),
    ],
)
def test_numbers_the_sources_do_not_support_fail(reply: str, reason: str) -> None:
    grounding = Grounding.build(SOURCES, "How does this work?")
    found = [check_grounding(s, grounding) for s in split_sentences(reply)]
    failed = [f for f in found if f is not None]
    assert [f.problem for f in failed] == [Problem.UNSUPPORTED_NUMBER]
    assert failed[0].reason == reason


def test_the_log_fields_hold_no_text_or_numbers() -> None:
    grounding = Grounding.build(SOURCES, "?")
    found = check_grounding("You can return it within 30 days [1].", grounding)
    assert found is not None
    assert found.log_fields(len(SOURCES)) == {
        "reason": "number_not_in_cited_sources",
        "count": 1,
        "cited": [1],
        "sources_sent": 4,
    }


def test_numbers_and_citations_are_read_as_values() -> None:
    assert numbers("₹1,499.00, Rs. 1,00,000 and १४ दिन") == {"1499", "100000", "14"}
    assert numbers("twenty-one days, two hundred rupees, sau rupaye") == {"21", "200", "100"}
    assert numbers("this one, do it, ek baar") == set()
    assert numbers("one day, do din, एक दिन") == {"1", "2"}
    assert numbers("see [1] and 【2】") == set()
    assert citations("a [1][3], b [2, 4], c [5-6], d 【7†source】") == [1, 3, 2, 4, 5, 6, 7]


A03_CHUNKS = ["Yes, innerwear can be returned, and you have up to 9", "0 days to do so [", "9]."]


def test_a_failed_sentence_never_streams_its_number_or_citation() -> None:
    grounding = Grounding.build(SOURCES, "Can I return innerwear?")
    gate = SentenceGate(lambda s: (f.problem if (f := check_grounding(s, grounding)) else None),
                        DOCUMENT_TRIGGER)  # fmt: skip
    shown = "".join(gate.feed(chunk) for chunk in A03_CHUNKS) + gate.flush()
    assert "9" not in shown and "[" not in shown
    assert gate.problem is Problem.UNKNOWN_SOURCE


RETURN_SOURCES = [
    "Return and exchange policy\nReturn window\nYou can return an item within 14 days of "
    "delivery. For example, an order delivered on 1 March can be returned until 15 March.",
]
TODAY = date(2026, 12, 29)
DELIVERED = date(2026, 3, 10)
LAST_RETURN = last_return_date(
    datetime(DELIVERED.year, DELIVERED.month, DELIVERED.day, tzinfo=STORE_TIMEZONE)
)


def _return_problems(reply: str, question: str, *, dates: tuple[date, ...] = ()) -> list[Problem]:
    grounding = Grounding.build(RETURN_SOURCES, question, dates=dates, today=TODAY)
    found = [check_grounding(sentence, grounding) for sentence in split_sentences(reply)]
    return [f.problem for f in found if f is not None]


def test_a_computed_return_date_is_allowed_only_as_that_full_date() -> None:
    question = "An order delivered on 10 March can be returned until which date?"
    assert LAST_RETURN == date(2026, 3, 24)
    assert _return_problems("You can return the order until 24 March 2026 [1].", question) == []
    assert _return_problems("You can return it until 2026-03-24 [1].", question) == []
    # The day and year of that date are not allowed as standalone numbers.
    assert _return_problems("You can return it within 24 days [1].", question) == [
        Problem.UNSUPPORTED_NUMBER
    ]
    assert _return_problems("Returns stay open through 2026 [1].", question) == [
        Problem.UNSUPPORTED_NUMBER
    ]
    # A nearby invented date is still blocked.
    assert _return_problems("You can return it until 30 March 2026 [1].", question) == [
        Problem.UNSUPPORTED_NUMBER
    ]
    # Stating the full date does not also allow the same day as a count.
    assert _return_problems(
        "You can return it until 24 March 2026, which is 24 days after delivery [1].",
        question,
    ) == [Problem.UNSUPPORTED_NUMBER]


def test_a_tool_date_is_allowed_only_as_that_full_date() -> None:
    question = "When is the last day to return this order?"
    tool_day = date(2026, 12, 24)
    assert (
        _return_problems(
            "The last day to ask for a return is 24 December 2026 [1].",
            question,
            dates=(tool_day,),
        )
        == []
    )
    assert _return_problems("You still have 24 days [1].", question, dates=(tool_day,)) == [
        Problem.UNSUPPORTED_NUMBER
    ]
    assert _return_problems("The last day is in 2026 [1].", question, dates=(tool_day,)) == [
        Problem.UNSUPPORTED_NUMBER
    ]


def test_a_valid_answer_streams_whole() -> None:
    grounding = Grounding.build(SOURCES, "How long do refunds take?")
    gate = SentenceGate(lambda s: (f.problem if (f := check_grounding(s, grounding)) else None),
                        DOCUMENT_TRIGGER)  # fmt: skip
    chunks = [
        "Banks take ",
        "5",
        " to 7 business",
        " days [",
        "2]. Innerwear ",
        "can't be returned.",
    ]
    shown = "".join(gate.feed(chunk) for chunk in chunks) + gate.flush()
    assert shown == "".join(chunks) and gate.problem is None
