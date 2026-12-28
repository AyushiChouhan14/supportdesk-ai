import pytest

from app.services.intent import is_follow_up, is_order_question


@pytest.mark.parametrize(
    "text",
    [
        "mera order kahan hai?",
        "Mera order kaha hai",
        "meri kurta kab aayegi?",
        "order abhi tak nahi aaya",
        "Where is my order?",
        "When will my parcel arrive?",
        "track my order please",
        "What's the status of DRP-10003?",
        "drp-10003 ka status batao",
        "Can I return my jeans?",
        "I want to exchange my kurta for a bigger size",
        "I ordered a dress last week, can I return it?",
        "maine order kiya tha, kab aayega?",
        "मेरा ऑर्डर कहाँ है?",
        "मेरा पार्सल कब आएगा?",
    ],
)
def test_order_questions_are_recognised(text: str) -> None:
    assert is_order_question(text)


@pytest.mark.parametrize(
    "text",
    [
        "Can I return innerwear?",
        "refund kab milega?",
        "How long does delivery take?",
        "Is shipping free?",
        "Do you sell laptops?",
        "laptop bechte ho kya?",
        "क्या आप मोबाइल फोन बेचते हैं?",
        "What size should I buy?",
        "exchange rules?",
    ],
)
def test_policy_and_off_topic_questions_are_not_order_questions(text: str) -> None:
    assert not is_order_question(text)


@pytest.mark.parametrize(
    "text",
    ["and for this one?", "aur iska?", "kab tak aayega?", "इसका क्या?", "and that?",
     "could you also check the same thing for the other order please",
     "and could you please do the same check for DRP-10002 as well"],
)  # fmt: skip
def test_follow_ups_are_recognised(text: str) -> None:
    assert is_follow_up(text)


@pytest.mark.parametrize(
    "text",
    ["Do you accept cash on delivery for orders above two thousand rupees?",
     "refund kitne din mein bank account mein milega mujhe batao"],
)  # fmt: skip
def test_standalone_questions_are_not_follow_ups(text: str) -> None:
    assert not is_follow_up(text)
