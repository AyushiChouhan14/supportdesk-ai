"""Rough language detection for English, Hindi and Hinglish customer messages.

Good enough to pick the language of fixed replies and to tell the LLM which language to
answer in. It never decides anything that matters for permissions or eligibility.
"""

import re
from typing import Literal

from app.core.chat import Language

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN = re.compile(r"[A-Za-z]")
WORD = re.compile(r"[\w\u0900-\u097F]+", re.UNICODE)

# Common Hindi words as typed in Latin script. Words that are also common in English
# ("me", "to", "the", "us", "par") are left out, or they would turn English into Hinglish.
HINGLISH_MARKERS = frozenset(
    """
    hai hain hoon hun hu tha thi kya kyaa kyu kyun kyon kaise kaisa kaisi kab kitna
    kitne kitni kahan kaha kaun kon nahi nahin nhi na mera meri mere mujhe mujhko
    hum humara hamara aap aapka aapki tum tumhara apna apni ka ki ke ko se mein mai
    aur ya bhi toh bhai yaar karna karni karo karu karun kar kiya kiye kijiye sakta sakti
    sakte sakenge hoga hogi honge raha rahi rahe chahiye chaiye wapas wapis vapas paisa
    paise hafta jaldi abhi kal parso accha acha theek thik haan ji batao bataiye
    bataye dijiye milega milegi milenge mil gaya gayi diya liya lena dena wala wali wale
    agar lekin sirf kuch koi ek teen naya nayi purana kapda kapde saiz badalna badal
    laut lautana ho hota hoti hote lagta lagti lagega lagegi lagenge milta milti milte
    bechte bechta bechti dete deta deti karte karta karti chahte chahta chahti jaata
    jaati jaate sakta skta skte rakhna rakha tak aayega aayegi aaega aaegi ayega ayegi
    aayenge pahunchega pahunchegi pahuchega pahuchegi
    """.split()
)

_GREETING_WORDS = frozenset(
    """
    hi hello hey hii hiii namaste namaskar hola good morning evening afternoon there
    sir maam madam ji नमस्ते नमस्कार जी
    """.split()
)
_THANKS_WORDS = frozenset(
    """
    thanks thank you thx ty ok okay okk cool great bye goodbye shukriya dhanyavad
    dhanyawad accha acha theek thik hai got it
    धन्यवाद शुक्रिया ठीक है अच्छा
    """.split()
)
_FILLER_WORDS = frozenset("a lot so much very bahut bohot dear team".split())


def words(text: str) -> list[str]:
    return [word.lower() for word in WORD.findall(text)]


def detect_language(text: str) -> Language:
    devanagari = len(_DEVANAGARI.findall(text))
    latin = len(_LATIN.findall(text))
    if devanagari and devanagari >= latin:
        return Language.HINDI
    tokens = words(text)
    if not tokens:
        return Language.ENGLISH
    markers = sum(1 for token in tokens if token in HINGLISH_MARKERS)
    # Two markers, or one in a very short message ("refund kab?"), reads as Hinglish.
    if markers >= 2 or (markers == 1 and len(tokens) <= 3):
        return Language.HINGLISH
    return Language.ENGLISH


SmallTalk = Literal["greeting", "thanks"]


def small_talk(text: str) -> SmallTalk | None:
    """Classifies a short greeting ("hi", "namaste ji") or thanks ("thanks a lot", "ok
    ji") that has no question in it. Anything else returns None."""
    tokens = words(text)
    if not tokens or len(tokens) > 5 or "?" in text:
        return None
    if not all(t in _GREETING_WORDS | _THANKS_WORDS | _FILLER_WORDS for t in tokens):
        return None
    return "thanks" if any(t in _THANKS_WORDS for t in tokens) else "greeting"
