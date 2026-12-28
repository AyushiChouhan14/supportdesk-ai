import pytest
from tests.retrieval_cases import KNOWN_MISSES, PURE_HINGLISH

from app.core.chat import Language
from app.services.language import detect_language, small_talk


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Can I return innerwear?", Language.ENGLISH),
        ("What is the return window for kurtas?", Language.ENGLISH),
        ("I want to exchange this for a size M", Language.ENGLISH),
        ("refund kab tak milega?", Language.HINGLISH),
        ("return kitne din me kar sakte hai?", Language.HINGLISH),
        ("laptop bechte ho kya?", Language.HINGLISH),
        ("refund kab?", Language.HINGLISH),
        ("DRP-10006 kab tak aayega?", Language.HINGLISH),
        ("My order DRP-10005 kab pahunchega?", Language.HINGLISH),
        ("रिफंड कितने दिन में मिलेगा?", Language.HINDI),
        ("क्या मैं order DRP-10001 return कर सकता हूँ?", Language.HINDI),
        ("", Language.ENGLISH),
        ("???", Language.ENGLISH),
    ],
)
def test_detects_english_hindi_and_hinglish(text: str, expected: Language) -> None:
    assert detect_language(text) is expected


def test_english_words_shared_with_hindi_are_not_markers() -> None:
    # "me", "to" and "main" are common English words.
    assert detect_language("Send me the main size chart to compare") is Language.ENGLISH


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hi", "greeting"),
        ("Hello there!", "greeting"),
        ("namaste ji", "greeting"),
        ("नमस्ते", "greeting"),
        ("thanks a lot", "thanks"),
        ("ok ji", "thanks"),
        ("धन्यवाद", "thanks"),
        ("hi, can I return this?", None),
        ("thanks, but where is my refund", None),
        ("refund", None),
    ],
)
def test_small_talk(text: str, expected: str | None) -> None:
    assert small_talk(text) == expected


@pytest.mark.parametrize("question", [q for q, _ in PURE_HINGLISH + KNOWN_MISSES[1:]])
def test_labelled_romanized_hindi_is_hinglish(question: str) -> None:
    assert detect_language(question) is Language.HINGLISH
