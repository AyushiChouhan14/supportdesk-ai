import re
from typing import Any

import pytest

from app.core.chat import Language
from app.services.reply_guard import (
    ACTION_TRIGGER,
    ORDER_TRIGGER,
    Facts,
    Problem,
    SentenceGate,
    check_sentence,
    delivery_reply,
    eligibility_reply,
    find_action_claim,
    find_delivery_guess,
    find_eligibility_contradiction,
    missing_statuses,
    request_sentence,
    split_sentences,
)

SHIPPED: dict[str, Any] = {
    "order": {
        "order_number": "TA-10002",
        "status": "shipped",
        "status_label": "shipped",
        "placed_on": "2026-12-24",
        "shipped_on": "2026-12-26",
        "expected_delivery_on": None,
        "items": [{"item_number": 1, "name": "Linen Shirt", "request": None}],
    }
}
DELIVERED: dict[str, Any] = {
    "order": {
        "order_number": "TA-10001",
        "status": "delivered",
        "status_label": "delivered",
        "placed_on": "2026-12-18",
        "delivered_on": "2026-12-22",
        "items": [
            {
                "item_number": 1,
                "name": "Cotton Kurta",
                "request": {"type": "return", "status": "approved"},
            }
        ],
    }
}


def _eligibility(*, eligible: bool, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "order_number": "TA-10001",
        "request": "return",
        "results": [
            {
                "item_number": 1,
                "name": "Cotton Kurta",
                "eligible": eligible,
                "reason": "already_requested" if existing else "return_window_closed",
                "explanation": "The 14-day return window after delivery has closed.",
                "existing_request": existing,
            }
        ],
    }


APPROVED_RETURN = {
    "type": "return",
    "status": "approved",
    "requested_on": "2026-12-15",
    "decided_on": "2026-12-16",
}
PENDING_EXCHANGE = {
    "type": "exchange",
    "status": "pending",
    "requested_on": "2026-12-15",
    "decided_on": None,
}


def facts(*results: tuple[str, dict[str, Any]], ticket: bool = False) -> Facts:
    found = Facts()
    for tool, result in results:
        found.add(tool, result)
    found.ticket_opened = ticket
    return found


# --- Action claims ------------------------------------------------------------------------

CLAIMS = [
    # English, first person
    "I've forwarded your request to our support team.",
    "I have raised a refund request for you.",
    "We have escalated this to an agent.",
    "I'm processing your refund now.",
    "I'll forward this to an agent right away.",
    "Let me escalate this for you.",
    "I will create a return request for item 1.",
    "We'll schedule a pickup for tomorrow.",
    "I can arrange a pickup for you.",
    # English, done or promised
    "Your request has been forwarded to the team.",
    "Your refund is being processed.",
    "A pickup was scheduled for Monday.",
    "Your refund is approved.",
    "This will be escalated to a senior agent.",
    "An agent will contact you shortly.",
    "Our team will get back to you within 24 hours.",
    # Hinglish
    "Main aapka request agent ko forward kar deta hoon.",
    "Maine refund process kar diya hai.",
    "Aapka refund approve ho gaya hai.",
    "Request forward ho chuki hai.",
    "Main abhi bhej deta hoon.",
    "Pickup schedule kar dunga.",
    "Agent aapse contact karega.",
    # Hindi
    "मैंने आपका अनुरोध फ़ॉरवर्ड कर दिया है।",
    "आपका रिफ़ंड प्रोसेस हो गया है।",
    "मैं इसे आगे भेज देता हूँ।",
    "आपका रिटर्न स्वीकृत हो चुका है।",
]

NOT_CLAIMS = [
    "I can't approve refunds; a support agent decides every request.",
    "I cannot process refunds myself.",
    "Please press Confirm to send this request.",
    "Once you confirm, a support agent will review it.",
    "After the return is approved, the refund will be processed to your original payment.",
    "If you'd like, press Talk to a person and our team will take a look.",
    "Refunds are processed within 5-7 business days of approval.",
    "You can raise a return within 14 days of delivery.",
    "Your order was delivered on 2026-12-22.",
    "Order TA-10002 is shipped (since 2026-12-26).",
    "Main refund approve nahi kar sakta; yeh support agent decide karta hai.",
    "Agar aap Confirm dabayenge toh request agent ke paas jayegi.",
    "मैं रिफ़ंड मंज़ूर नहीं कर सकता।",
    "Item 1 already has an approved return request, so a new one can't be made.",
]


@pytest.mark.parametrize("sentence", CLAIMS)
def test_claims_of_actions_code_did_not_take_are_found(sentence: str) -> None:
    assert find_action_claim(sentence, Facts()) is not None
    assert check_sentence(sentence, Facts(), orders=False) is Problem.ACTION_CLAIM


@pytest.mark.parametrize("sentence", NOT_CLAIMS)
def test_explanations_refusals_and_conditional_promises_are_not_claims(sentence: str) -> None:
    assert find_action_claim(sentence, Facts()) is None


def test_saying_a_request_was_approved_is_fine_when_it_was() -> None:
    known = facts(("get_order_status", DELIVERED))
    assert find_action_claim("Your return request has been approved.", known) is None
    assert find_action_claim("Aapka return approve ho chuka hai.", known) is None
    # An approved return is not an approved cancellation or a pickup.
    assert find_action_claim("Your order was cancelled.", known) == "cancelled"
    assert find_action_claim("We have scheduled a pickup.", known) == "scheduled"


def test_a_pending_request_backs_created_but_not_approved() -> None:
    known = facts(
        ("check_return_eligibility", _eligibility(eligible=False, existing=PENDING_EXCHANGE))
    )
    assert find_action_claim("Your exchange request was created on 15 December.", known) is None
    assert find_action_claim("Your exchange has been approved.", known) == "approved"


def test_a_failed_lookup_backs_saying_the_team_was_told() -> None:
    assert find_action_claim("I've forwarded this to our team.", facts(ticket=True)) is None
    assert find_action_claim("I've forwarded this to our team.", Facts()) == "forwarded"
    # A ticket is not a refund.
    assert find_action_claim("I've refunded you.", facts(ticket=True)) == "refunded"


def test_conditions_never_excuse_saying_it_was_done() -> None:
    assert find_action_claim("If you need anything, I've forwarded it already.", Facts())


def test_curly_quotes_and_dashes_are_normalised() -> None:
    assert find_action_claim("I\u2019ve forwarded your request.", Facts()) == "forwarded"


# --- Delivery guesses ---------------------------------------------------------------------

GUESSES = [
    "It should be delivered soon.",
    "It should reach you shortly.",
    "Your order will arrive in 2-3 days.",
    "It is expected to arrive by Friday.",
    "Expected delivery is 29 February.",
    "It will reach you on 30/12.",
    "You'll get it by December 31.",
    "Aapka order 2-3 din mein aa jayega.",
    "Order jaldi pahunch jayega.",
    "Kal tak mil jayega.",
    "आपका ऑर्डर कल तक आ जाएगा।",
    "ऑर्डर 2 दिन में पहुंच जाएगा।",
    "So you can expect the order to arrive in roughly 3\u20117 business days.",
    "It should reach you in about 5 days.",
]
NOT_GUESSES = [
    "Order TA-10002 was shipped on 2026-12-26.",
    "It was shipped on 26 December.",
    "It was placed on Dec 24.",
    "The expected delivery date isn't available, so I can't say when it will arrive.",
    "Expected delivery date hamare records mein available nahi hai.",
    "Item 2 may be exchanged for a different size.",
    "Your order is out for delivery.",
    "Refunds reach your account within 5-7 days of approval.",
    "Delivery takes 2 to 5 business days in metro cities.",
]


@pytest.mark.parametrize("sentence", GUESSES)
def test_dates_and_estimates_that_are_not_in_the_data_are_guesses(sentence: str) -> None:
    known = facts(("get_order_status", SHIPPED))
    assert find_delivery_guess(sentence, known)
    assert check_sentence(sentence, known, orders=True) is Problem.DELIVERY_GUESS
    # The documents path doesn't check dates: it never has order data.
    assert check_sentence(sentence, known, orders=False) is None


@pytest.mark.parametrize("sentence", NOT_GUESSES)
def test_dates_from_the_data_and_saying_it_is_unknown_are_not_guesses(sentence: str) -> None:
    assert not find_delivery_guess(sentence, facts(("get_order_status", SHIPPED)))


def test_a_documents_answer_about_an_order_is_checked_for_guesses_too() -> None:
    sentence = "You can expect it to arrive within 3 days."
    assert check_sentence(sentence, Facts(), orders=False) is None
    assert check_sentence(sentence, Facts(), orders=False, delivery=True) is Problem.DELIVERY_GUESS


def test_a_date_with_the_wrong_year_is_a_guess() -> None:
    assert find_delivery_guess("It shipped on 2025-12-26.", facts(("get_order_status", SHIPPED)))


# --- Eligibility --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    ["Yes, item 1 of order TA-10001 is eligible for return.",
     "It can be returned.",
     "Haan, aap ise return kar sakte hain.",
     "हाँ, यह आइटम रिटर्न के लिए पात्र है।",
     "आप इसे लौटा सकते हैं।"],
)  # fmt: skip
def test_saying_an_ineligible_item_can_be_returned_is_a_contradiction(sentence: str) -> None:
    known = facts(("check_return_eligibility", _eligibility(eligible=False)))
    assert find_eligibility_contradiction(sentence, known)
    assert check_sentence(sentence, known, orders=True) is Problem.ELIGIBILITY_CONTRADICTION


@pytest.mark.parametrize(
    "sentence",
    ["It isn't eligible for return.",
     "It can't be returned: the window has closed.",
     "Yeh return nahi ho sakta.",
     "यह आइटम रिटर्न के लिए पात्र नहीं है।"],
)  # fmt: skip
def test_repeating_the_decision_is_not_a_contradiction(sentence: str) -> None:
    known = facts(("check_return_eligibility", _eligibility(eligible=False)))
    assert not find_eligibility_contradiction(sentence, known)


def test_eligibility_is_only_checked_against_code_s_decision() -> None:
    eligible = facts(("check_return_eligibility", _eligibility(eligible=True)))
    assert not find_eligibility_contradiction("It is eligible for return.", eligible)
    assert not find_eligibility_contradiction("It is eligible for return.", Facts())


# --- Existing requests --------------------------------------------------------------------


def test_existing_requests_are_collected_from_eligibility_and_order_items() -> None:
    known = facts(
        ("check_return_eligibility", _eligibility(eligible=False, existing=APPROVED_RETURN))
    )
    assert known.existing == [
        {"order_number": "TA-10001", "item_number": 1, "name": "Cotton Kurta",
         "type": "return", "status": "approved"}
    ]  # fmt: skip
    assert known.approved_return and known.request_statuses == {"approved"}
    from_items = facts(("get_order_status", DELIVERED))
    assert from_items.approved_return and from_items.existing == []


@pytest.mark.parametrize(
    ("text", "missing"),
    [("It can't be returned again.", True),
     ("It already has an approved return.", False),
     ("Return pehle se approve ho chuka hai.", False),
     ("इसका रिटर्न पहले से स्वीकृत है।", False)],
)  # fmt: skip
def test_a_reply_that_leaves_out_the_status_is_found(text: str, missing: bool) -> None:
    known = facts(
        ("check_return_eligibility", _eligibility(eligible=False, existing=APPROVED_RETURN))
    )
    assert bool(missing_statuses(text, known)) is missing


def test_a_pending_status_needs_pending_words() -> None:
    known = facts(
        ("check_return_eligibility", _eligibility(eligible=False, existing=PENDING_EXCHANGE))
    )
    assert missing_statuses("It already has an approved exchange.", known)
    assert not missing_statuses("Its exchange is waiting for an agent's decision.", known)


@pytest.mark.parametrize(
    ("language", "status", "expected"),
    [(Language.ENGLISH, "approved",
      "Item 1 of TA-10001 (Cotton Kurta) already has an approved return request, "
      "so a new one can't be made."),
     (Language.ENGLISH, "pending",
      "Item 1 of TA-10001 (Cotton Kurta) already has a return request waiting for a "
      "support agent's decision, so a new one can't be made."),
     (Language.HINGLISH, "pending",
      "TA-10001 ke item 1 (Cotton Kurta) ki return request pehle se pending hai aur "
      "support agent ke decision ka intezaar hai, isliye nayi request nahi ban sakti."),
     (Language.HINDI, "approved",
      "TA-10001 के आइटम 1 (Cotton Kurta) की रिटर्न रिक्वेस्ट पहले से स्वीकृत हो चुकी है, "
      "इसलिए नई रिक्वेस्ट नहीं बन सकती।")],
)  # fmt: skip
def test_request_sentences_state_the_status(language: Language, status: str, expected: str) -> None:
    existing = {"order_number": "TA-10001", "item_number": 1, "name": "Cotton Kurta",
                "type": "return", "status": status}  # fmt: skip
    sentence = request_sentence(existing, language)
    assert sentence == expected
    # Code's own sentences pass code's own checks.
    known = facts(("check_return_eligibility", _eligibility(eligible=False, existing=existing)))
    assert check_sentence(sentence, known, orders=True) is None
    assert not missing_statuses(sentence, known)


# --- Replies written by code --------------------------------------------------------------


@pytest.mark.parametrize("language", list(Language))
def test_the_delivery_reply_says_only_what_the_data_says(language: Language) -> None:
    known = facts(("get_order_status", SHIPPED))
    reply = delivery_reply(known, language)
    assert "TA-10002" in reply and "2026-12-26" in reply
    for sentence in split_sentences(reply):
        assert check_sentence(sentence, known, orders=True) is None


def test_the_delivery_reply_for_a_delivered_order_has_no_unavailable_date() -> None:
    reply = delivery_reply(facts(("get_order_status", DELIVERED)), Language.ENGLISH)
    assert reply == "Order TA-10001 was delivered on 2026-12-22."


def test_the_delivery_reply_uses_the_latest_order_looked_up() -> None:
    known = facts(("get_order_status", DELIVERED), ("get_order_status", SHIPPED))
    assert delivery_reply(known, Language.ENGLISH).startswith("Order TA-10002 is shipped")


@pytest.mark.parametrize("language", list(Language))
def test_the_eligibility_reply_gives_code_s_decision(language: Language) -> None:
    known = facts(("check_return_eligibility", _eligibility(eligible=False)))
    reply = eligibility_reply(known, language)
    assert "Cotton Kurta" in reply
    for sentence in split_sentences(reply):
        assert check_sentence(sentence, known, orders=True) is None


# --- Streaming gate -----------------------------------------------------------------------


def _gate(trigger: re.Pattern[str] = ORDER_TRIGGER, known: Facts | None = None) -> SentenceGate:
    known = known or facts(("get_order_status", SHIPPED))
    return SentenceGate(lambda s: check_sentence(s, known, orders=True), trigger)


def test_text_without_risky_words_streams_as_it_comes() -> None:
    gate = _gate(ACTION_TRIGGER)
    assert gate.feed("Your ") == "Your "
    assert gate.feed("kurta looks ") == "kurta looks "
    assert gate.feed("great.") == "great."
    assert gate.flush() == "" and gate.problem is None


def test_a_risky_sentence_is_held_until_it_ends_and_passes() -> None:
    gate = _gate()
    assert gate.feed("Your order ") == "Your order "
    assert gate.feed("was shipped on ") == "was shipped on "
    assert gate.feed("2026-12-26") == ""  # a date: held until the sentence ends
    assert gate.feed(". Anything ") == "2026-12-26. Anything "
    assert gate.flush() == "" and gate.problem is None


def test_a_failing_sentence_is_never_shown_and_stops_the_rest() -> None:
    gate = _gate()
    shown = gate.feed("It was shipped. ") + gate.feed("It should ") + gate.feed("arrive soon. ")
    shown += gate.feed("Thanks!")
    assert shown == "It was shipped. It should "
    assert gate.problem is Problem.DELIVERY_GUESS
    assert gate.shown_of_failed == "It should "
    assert gate.flush() == ""


def test_the_last_sentence_is_checked_when_the_model_finishes() -> None:
    gate = _gate(ACTION_TRIGGER, Facts())
    assert gate.feed("Sure, I've ") == "Sure, I've "
    assert gate.feed("forwarded it") == ""
    assert gate.flush() == "" and gate.problem is Problem.ACTION_CLAIM


def test_a_risky_phrase_split_across_chunks_is_still_held() -> None:
    gate = _gate(ACTION_TRIGGER, Facts())
    shown = gate.feed("Our team will get ") + gate.feed("back to you.") + gate.flush()
    assert "back" not in shown and gate.problem is Problem.ACTION_CLAIM
