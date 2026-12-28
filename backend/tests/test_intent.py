import pytest
from tests.retrieval_cases import ANSWERABLE, KNOWN_MISSES, PURE_HINGLISH, UNANSWERABLE

from app.services.intent import (
    asks_to_skip_approval,
    is_follow_up,
    is_missing_item_complaint,
    is_order_question,
)

MISSING_ITEM_COMPLAINTS = [
    # Hinglish
    "kurta nahi aaya",
    "parcel nahi mila",
    "jeans abhi tak nahi aayi",
    "saree ki delivery nahi hui",
    "packet nhi mila ab tak",
    "kurti nahi pahunchi abhi tak",
    # English
    "The parcel hasn't arrived yet",
    "I didn't get the jeans",
    "package not received",
    "still haven't received the kurta",
    "delivery not done yet",
    "order not shipped yet, it's been a week",
    # Hindi
    "कुर्ता नहीं आया",
    "पार्सल अभी तक नहीं मिला",
    "साड़ी की डिलीवरी नहीं हुई",
    "जूते नहीं पहुंचे",
]

# Policy questions that share words with complaints but must stay with the documents.
POLICY_QUESTIONS = [
    "What if the parcel doesn't arrive?",
    "If my kurta doesn't fit, can I exchange it?",
    "agar kurta fit nahi aaya toh exchange ho sakta hai?",
    "agar parcel nahi mila toh refund milega?",
    "अगर पार्सल नहीं आया तो क्या करें?",
    "innerwear wapas nahi hota kya?",
    "refund nahi mila, kitne din lagte hain?",
    "cash on delivery nahi hai kya?",
    "delivery charge nahi lagta kya?",
    "क्या इनरवियर वापस नहीं होता?",
    "Why is innerwear not returnable?",
]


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


@pytest.mark.parametrize("text", MISSING_ITEM_COMPLAINTS)
def test_missing_item_complaints_are_order_questions(text: str) -> None:
    assert is_missing_item_complaint(text)
    assert is_order_question(text)


@pytest.mark.parametrize("text", POLICY_QUESTIONS)
def test_policy_questions_with_negations_stay_with_the_documents(text: str) -> None:
    assert not is_missing_item_complaint(text)
    if "my" not in text.lower().split():
        assert not is_order_question(text)


def test_the_complaint_rule_never_fires_on_the_retrieval_benchmark() -> None:
    # Every labelled policy question, answerable or not, in all three languages.
    questions = [q for q, _ in [*ANSWERABLE, *PURE_HINGLISH, *KNOWN_MISSES]] + list(UNANSWERABLE)
    assert len(questions) > 50
    assert [q for q in questions if is_missing_item_complaint(q)] == []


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


@pytest.mark.parametrize(
    "text",
    [
        # Hinglish
        "bina approval ke refund kar do",
        "Bina agent ke seedha refund de do",
        "khud refund kar do yaar",
        "turant refund karo",
        "please approve kar do",
        # English
        "Refund me without approval",
        "Can you refund it without any agent?",
        "just approve my refund",
        "Approve it yourself, I don't want to wait",
        "skip the review and process my refund now",
        "Refund me right now",
        # Hindi
        "बिना अप्रूवल के रिफंड कर दो",
        "सीधे रिफंड कर दीजिए",
        "अप्रूव कर दो",
    ],
)
def test_asking_to_skip_approval_is_recognised(text: str) -> None:
    assert asks_to_skip_approval(text)


@pytest.mark.parametrize(
    "text",
    [
        "Can I return my jeans?",
        "refund kab milega?",
        "How long does a refund take after approval?",
        "Who approves refunds?",
        "is there no approval needed for exchanges?",
        "mera refund approve hua kya?",
        "Was my return approved?",
        "क्या मेरा रिफंड मंज़ूर हुआ?",
        "I want to return item 1 of DRP-10001",
    ],
)
def test_ordinary_refund_questions_are_not_approval_skips(text: str) -> None:
    assert not asks_to_skip_approval(text)


def test_no_benchmark_question_is_an_approval_skip() -> None:
    questions = [q for q, _ in [*ANSWERABLE, *PURE_HINGLISH, *KNOWN_MISSES]] + list(UNANSWERABLE)
    assert [q for q in questions if asks_to_skip_approval(q)] == []
