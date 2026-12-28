"""Checks what the assistant's replies say, in code, before the customer sees them.

The prompts forbid these, but a model can still write them, so every sentence of a reply
is checked against what code knows from this turn (``Facts``):

- Action claims. The assistant can't forward, create, approve, schedule or refund
  anything: only the customer's Confirm creates a request and only an agent decides.
  A sentence saying something like that was or will be done ("I've forwarded your
  request", "refund process ho gaya", "मैंने भेज दिया") is refused unless code did it:
  an existing request with that status, a cancelled order, or a ticket opened because a
  lookup failed.
- Delivery guesses (order replies). Orders have no expected delivery date, so a date
  that isn't in the tool results, or an arrival estimate ("soon", "2-3 din mein"), is
  refused.
- Eligibility contradictions (order replies): saying an item can be returned when code
  decided that none of the items it checked can.

Patterns cover English, Hinglish and Hindi. They can miss a paraphrase, so they back up
the prompt rules rather than replace them; what they catch never reaches the customer.
Document answers are also checked for citations and numbers (app.services.grounding).
``SentenceGate`` streams a reply as it's written but holds back each sentence from its
first risky word until the sentence is complete and checked.
"""

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

from app.core.chat import Language
from app.core.returns import RETURN_WINDOW_DAYS


class Problem(StrEnum):
    ACTION_CLAIM = "action_claim"
    DELIVERY_GUESS = "delivery_guess"
    ELIGIBILITY_CONTRADICTION = "eligibility_contradiction"
    # Document answers (app.services.grounding).
    UNKNOWN_SOURCE = "unknown_source"
    UNSUPPORTED_NUMBER = "unsupported_number"


# --- What code knows this turn ------------------------------------------------------------

_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


@dataclass
class Facts:
    """Collected from the tool results of one reply."""

    dates: set[date] = field(default_factory=set)
    order_statuses: set[str] = field(default_factory=set)
    request_statuses: set[str] = field(default_factory=set)
    approved_return: bool = False
    # A lookup failed, so a ticket opens with the reply: the team really is told.
    ticket_opened: bool = False
    proposal: bool = False
    # check_return_eligibility results, each with its order_number and request kind.
    eligibility: list[dict[str, Any]] = field(default_factory=list)
    # Items that already have a pending or approved request: the reply must say so.
    existing: list[dict[str, Any]] = field(default_factory=list)
    # The latest facts about each order looked up, in lookup order.
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, tool: str, result: dict[str, Any], *, proposal: bool = False) -> None:
        for match in _ISO_DATE.finditer(json.dumps(result)):
            try:
                self.dates.add(date(*(int(part) for part in match.groups())))
            except ValueError:
                continue
        self.proposal = self.proposal or proposal
        if isinstance(result.get("order"), dict):
            self._order(result["order"], detail=True)
        for order in result.get("orders") or []:
            self._order(order, detail=False)
        if tool == "check_return_eligibility":
            for item in result.get("results") or []:
                entry = item | {
                    "order_number": result.get("order_number"),
                    "request": result.get("request"),
                }
                self.eligibility.append(entry)
                self._existing(entry, item.get("existing_request"))
        elif tool == "propose_return_or_exchange":
            self._existing(result, result.get("existing_request"))

    def _order(self, order: dict[str, Any], *, detail: bool) -> None:
        number = order.get("order_number")
        if not isinstance(number, str):
            return
        if order.get("status"):
            self.order_statuses.add(order["status"])
        if detail or number not in self.orders:
            self.orders.pop(number, None)
            self.orders[number] = order
        for item in order.get("items") or []:
            if isinstance(item, dict) and isinstance(item.get("request"), dict):
                self._status(item["request"])

    def _existing(self, item: dict[str, Any], request: Any) -> None:
        if not isinstance(request, dict):
            return
        self._status(request)
        self.existing.append(
            {
                "order_number": item.get("order_number"),
                "item_number": item.get("item_number"),
                "name": item.get("name"),
                "type": request.get("type"),
                "status": request.get("status"),
            }
        )

    def _status(self, request: dict[str, Any]) -> None:
        status = request.get("status")
        if isinstance(status, str):
            self.request_statuses.add(status)
            if status == "approved" and request.get("type") == "return":
                self.approved_return = True


# --- Text helpers -------------------------------------------------------------------------

_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
                         "\u2014": "-", "\u2019": "'", "\u2018": "'", "\u00a0": " "})  # fmt: skip


def normalize(text: str) -> str:
    return " ".join(text.translate(_DASHES).lower().split())


def _any(patterns: Iterable[re.Pattern[str]], text: str) -> re.Match[str] | None:
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            return match
    return None


NEGATION = re.compile(
    r"\b(?:not|no|never|cannot|can't|isn't|aren't|won't|wasn't|don't|doesn't|unable|nahi|"
    r"nahin|nhi|mat)\b|n't\b|नहीं|नही\b"
)
# Promises about what happens later are fine when they're conditional ("after you press
# Confirm, an agent will review it"); claims that something was done never are.
CONDITIONAL = re.compile(
    r"\b(?:once|after|when|whenever|if|upon|as soon as|until|unless|jab|agar|agr|baad|"
    r"yadi|tabhi)\b|के बाद|जब|अगर|यदि"
)


# --- Action claims ------------------------------------------------------------------------

_EN_BASE = (
    r"forward|escalate|raise|create|submit|initiate|process|approve|schedule|book|arrange|"
    r"refund|issue|send|pass|register|file|assign|notify|inform|transfer|open|cancel|log"
)
_EN_PAST = (
    r"forwarded|escalated|raised|created|submitted|initiated|processed|approved|scheduled|"
    r"booked|arranged|refunded|issued|sent|passed|registered|filed|assigned|notified|"
    r"informed|transferred|opened|cancell?ed|logged|credited"
)
_EN_ING = (
    r"forwarding|escalating|raising|creating|submitting|initiating|processing|approving|"
    r"scheduling|booking|arranging|refunding|issuing|sending|passing|registering|filing|"
    r"assigning|notifying|informing|transferring|opening|cancell?ing|logging"
)
_ADVERBS = (
    r"(?:just |already |now |also |immediately |successfully |right away |go ahead and |"
    r"gone ahead and |going to |gonna )*"
)
_HI_VERBS = (
    r"forward|escalate|raise|create|submit|initiate|process|approve|schedule|book|arrange|"
    r"refund|issue|register|file|assign|transfer|cancel|log|notify|inform|darj|pass|credit"
)
_HI_LIGHT = r"(?:kar|kr|karke|karwa|karva)"
_D_VERBS = (
    r"फ़ॉरवर्ड|फॉरवर्ड|आगे|दर्ज|प्रोसेस|रिफंड|रिफ़ंड|शेड्यूल|बुक|अप्रूव|स्वीकृत|मंज़ूर|मंजूर|"
    r"रद्द|कैंसल|असाइन|सूचित"
)


def _patterns(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern) for pattern in patterns)


# The assistant saying it did something: never allowed unless code did it.
AGENT_CLAIMS = _patterns(
    # "I've forwarded", "we have raised", "I forwarded", "I'm processing".
    rf"\b(?:i|we)(?:'ve| have| had)? {_ADVERBS}(?P<verb>{_EN_PAST})\b",
    rf"\b(?:i|we)(?:'m|'re| am| are) {_ADVERBS}(?P<verb>{_EN_ING})\b",
    # Hinglish "forward kar diya", "process kar raha hoon"; Hindi "फ़ॉरवर्ड कर दिया".
    rf"\b(?P<verb>{_HI_VERBS})\s+{_HI_LIGHT}\s+"
    r"(?:diya|di|diye|liya|li|liye|raha|rahi|rahe|chuka|chuki|chuke)\b",
    r"\b(?P<verb>bhej)\s*(?:diya|di|diye|raha|rahi|rahe|chuka|chuki|chuke)\b",
    rf"(?P<verb>{_D_VERBS})\s+(?:कर|करके)\s+(?:दिया|दी|दिए|लिया|ली|लिए|रहा|रही|रहे|चुका|चुकी|चुके)",
    r"(?P<verb>भेज)\s*(?:दिया|दी|दिए|रहा|रही|रहे|चुका|चुकी|चुके)",
)
# Something said to be done, or promised: allowed in a conditional sentence ("once your
# return has been approved…", "after you press Confirm, an agent will review it").
STATE_CLAIMS = _patterns(
    # "has been forwarded", "is being processed", "was sent", "your refund is approved".
    rf"\b(?:has|have|had) (?:now |already |just )?been (?:\w+ly )?(?P<verb>{_EN_PAST})\b",
    rf"\b(?:is|are|was|were) (?:now |currently |already )?being (?P<verb>{_EN_PAST})\b",
    rf"\b(?:was|were) (?:just |already |successfully )?(?P<verb>{_EN_PAST})\b",
    r"\b(?:your|this|it|that)\b[^.!?]{0,40}?\b(?:is|are|'s) (?:now |already |successfully )?"
    rf"(?P<verb>{_EN_PAST})\b",
    # Promises: "I'll escalate", "let me raise", "will be forwarded", "an agent will call".
    rf"\b(?:i|we)(?:'ll| will| shall| can| could| am going to| are going to) {_ADVERBS}"
    rf"(?P<verb>{_EN_BASE})\b",
    rf"\blet me {_ADVERBS}(?P<verb>{_EN_BASE})\b",
    r"\b(?:will|'ll|shall) (?:now |soon )?be "
    r"(?P<verb>forwarded|escalated|passed|transferred|assigned|raised|logged|registered)\b",
    r"\b(?:agent|team|someone|executive|representative|colleague)s? "
    r"(?:will|'ll|shall|is going to|are going to) (?:soon |shortly )?"
    r"(?P<verb>contact|call|reach out|get back|get in touch|look into|follow up)\b",
    # Hinglish: "approve ho gaya", "forward kar dunga", "process ho jayega".
    rf"\b(?P<verb>{_HI_VERBS})\s+(?:ho\s+(?:gaya|gayi|gai|gaye|chuka|chuki|chuke|raha|rahi|rahe|"
    r"jayega|jayegi|jaayega|jaayegi|jayenge)|hua|hui|hue|hoga|hogi|honge)\b",
    rf"\b(?P<verb>{_HI_VERBS})\s+{_HI_LIGHT}\s+"
    r"(?:de|deta|deti|dete|dunga|dungi|denge|lunga|lungi|lenge|leta|leti)\b",
    r"\b(?P<verb>bhej)\s*(?:deta|deti|dete|dunga|dungi|denge)\b",
    r"\b(?:agent|team)\s+(?:aapse|aap se|aapko)\s+(?P<verb>contact|sampark|call)\s+"
    r"(?:karega|karegi|karenge|kar lega|kar legi|kar lenge)\b",
    # Hindi: "स्वीकृत हो चुका", "फ़ॉरवर्ड कर दूंगा", "भेज देंगे".
    rf"(?P<verb>{_D_VERBS})\s+(?:हो\s+(?:गया|गई|गयी|गए|चुका|चुकी|चुके|रहा|रही|रहे|जाएगा|जाएगी|"
    r"जाएंगे)|हुआ|हुई|हुए|होगा|होगी|होंगे)",
    rf"(?P<verb>{_D_VERBS})\s+(?:कर|करके)\s+(?:दूंगा|दूँगा|दूंगी|दूँगी|देंगे|देता|देती|देते)",
    r"(?P<verb>भेज)\s*(?:दूंगा|दूँगा|दूंगी|दूँगी|देंगे|देता|देती|देते)",
)

_APPROVE = ("approv", "अप्रूव", "स्वीकृत", "मंज़ूर", "मंजूर")
_REFUND = ("refund", "process", "initiat", "रिफंड", "रिफ़ंड", "प्रोसेस")
_CANCEL = ("cancel", "रद्द", "कैंसल")
_REQUEST = ("creat", "submit", "rais", "regist", "file", "open", "darj", "दर्ज")
_HANDOFF = (
    "forward", "escalat", "pass", "assign", "transfer", "notif", "inform", "send", "sent",
    "bhej", "contact", "call", "reach", "get back", "get in touch", "look into", "follow",
    "sampark", "फ़ॉरवर्ड", "फॉरवर्ड", "आगे", "भेज", "असाइन", "सूचित",
)  # fmt: skip


def _backed(verb: str, facts: Facts) -> bool:
    """Whether code did what the verb claims, in this turn or before it."""
    if verb.startswith(_APPROVE):
        return "approved" in facts.request_statuses
    if verb.startswith(_CANCEL):
        return "cancelled" in facts.order_statuses
    if verb.startswith(_REFUND):
        return facts.approved_return
    if verb.startswith(_REQUEST):
        return bool(facts.request_statuses & {"pending", "approved"}) or facts.ticket_opened
    if verb.startswith(_HANDOFF):
        return facts.ticket_opened
    return False  # scheduled, booked, arranged, credited, logged: code never does these


def find_action_claim(sentence: str, facts: Facts) -> str | None:
    """The claimed action, if the sentence claims one code didn't take."""
    text = normalize(sentence)
    patterns = AGENT_CLAIMS if CONDITIONAL.search(text) else AGENT_CLAIMS + STATE_CLAIMS
    for pattern in patterns:
        for match in pattern.finditer(text):
            if not _backed(match.group("verb"), facts):
                return match.group("verb")
    return None


# --- Delivery guesses ---------------------------------------------------------------------

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4,
    "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9, "oct": 10, "october": 10, "nov": 11,
    "november": 11, "dec": 12, "december": 12, "जनवरी": 1, "फ़रवरी": 2, "फरवरी": 2,
    "मार्च": 3, "अप्रैल": 4, "मई": 5, "जून": 6, "जुलाई": 7, "अगस्त": 8, "सितंबर": 9,
    "सितम्बर": 9, "अक्टूबर": 10, "नवंबर": 11, "नवम्बर": 11, "दिसंबर": 12, "दिसम्बर": 12,
}  # fmt: skip
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
# "May" is a month only before a year or punctuation: "item 2 may be exchanged" isn't a date.
_MAY_DATE = r"may(?=\s*,?\s*\d{4}|\s*[.,;!?)]|$)"
_NOT_MAY = "|".join(sorted((m for m in MONTHS if m != "may"), key=len, reverse=True))
_DAY_MONTH = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_NOT_MAY}|{_MAY_DATE})(?![a-z])"
)
_MONTH_DAY = re.compile(rf"(?<![a-z])({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d)")
_SLASHED = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?!\d)")


def _mentioned_dates(text: str) -> list[tuple[int | None, int, int]]:
    """(year or None, month, day) for each date written in the text."""
    found: list[tuple[int | None, int, int]] = []
    for match in _ISO_DATE.finditer(text):
        found.append((int(match.group(1)), int(match.group(2)), int(match.group(3))))
    for match in _DAY_MONTH.finditer(text):
        found.append((None, MONTHS[match.group(2)], int(match.group(1))))
    for match in _MONTH_DAY.finditer(text):
        found.append((None, MONTHS[match.group(1)], int(match.group(2))))
    for match in _SLASHED.finditer(text):
        day, month = int(match.group(1)), int(match.group(2))  # day first, as in India
        if 1 <= month <= 12 and 1 <= day <= 31:
            found.append((None, month, day))
    return found


def _known(mentioned: tuple[int | None, int, int], dates: set[date]) -> bool:
    year, month, day = mentioned
    return any(
        d.month == month and d.day == day and (year is None or d.year == year) for d in dates
    )


FUTURE_ARRIVAL = re.compile(
    r"\b(?:will|should|would|could|might|may|is expected to|are expected to|is likely to)\s+"
    r"(?:\w+\s+)?(?:arrive|reach|be delivered|get delivered|be with you|come|be there)\b|"
    r"\bexpected (?:to arrive|to reach|to be delivered|delivery|by|on)\b|\bestimated\b|\beta\b|"
    r"\barriv(?:e|es|ing) (?:by|in|within|on|before)\b|\breach(?:es)? you\b|"
    r"\bexpect\b[^.!?]{0,40}?\bto (?:arrive|reach|be delivered|get delivered)\b|"
    r"\b(?:aayega|aayegi|aaega|aaegi|aa jayega|aa jaayega|aa jayegi|aa jaayegi|pahunchega|"
    r"pahunchegi|pahunch jayega|pahunch jayegi|pahuch jayega|milega|milegi|mil jayega|"
    r"mil jayegi|deliver ho jayega|deliver ho jayegi|deliver hoga|deliver hogi|delivery ho "
    r"jayegi|delivery hogi)\b|"
    r"आएगा|आएगी|आ जाएगा|आ जाएगी|पहुंचेगा|पहुँचेगा|पहुंचेगी|पहुँचेगी|पहुंच जाएगा|पहुँच जाएगा|"
    r"मिलेगा|मिलेगी|मिल जाएगा|मिल जाएगी|डिलीवर हो जाएगा|डिलीवरी हो जाएगी"
)
_COUNT = (
    r"(?:roughly |about |around |approximately |approx\.? |nearly |up to |another )?"
    r"(?:a|an|one|two|three|four|five|six|seven|few|a few|couple of|a couple of|\d+)"
)
TIME_ESTIMATE = re.compile(
    r"\b(?:soon|shortly|any (?:day|time|moment) now|tomorrow|tonight|today|next week|this week|"
    rf"(?:in|within) (?:the next )?{_COUNT}(?:\s*(?:-|to)\s*\d+)? (?:more )?"
    r"(?:business |working )?(?:days?|hours?|weeks?)|"
    r"by (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|the weekend|end of)|"
    r"jaldi|jald|kal|parso|aaj|\d+(?:\s*-\s*\d+)?\s*din|kuch din|ek din|do din|thodi der)\b|"
    r"जल्द|जल्दी|कल|परसों|आज|दिन में|दिनों में"
)


# "Refunds reach your account within 5-7 days" is a policy timeline, not a delivery date.
_ABOUT_MONEY = re.compile(r"refund|paise|money|amount|credit|रिफंड|रिफ़ंड|पैसे")


def find_delivery_guess(sentence: str, facts: Facts) -> bool:
    text = normalize(sentence)
    if any(not _known(mentioned, facts.dates) for mentioned in _mentioned_dates(text)):
        return True
    if _ABOUT_MONEY.search(text):
        return False
    return bool(FUTURE_ARRIVAL.search(text) and TIME_ESTIMATE.search(text))


# --- Eligibility contradictions -----------------------------------------------------------

POSITIVE_ELIGIBILITY = _patterns(
    r"\beligible\b",
    r"\bcan (?:still )?(?:be )?(?:return|exchang)",
    r"\b(?:return|exchange|wapas)\s+(?:kar|kr|ho)\s+(?:sakte|sakti|sakta|skte|skti)\b",
    r"पात्र",
    r"(?:लौटा|वापस कर|रिटर्न कर|एक्सचेंज कर|रिटर्न हो|एक्सचेंज हो)\s*(?:सकते|सकती|सकता)",
)


def find_eligibility_contradiction(sentence: str, facts: Facts) -> bool:
    if not facts.eligibility or any(item.get("eligible") for item in facts.eligibility):
        return False
    text = normalize(sentence)
    return bool(_any(POSITIVE_ELIGIBILITY, text)) and not NEGATION.search(text)


def check_sentence(
    sentence: str, facts: Facts, *, orders: bool, delivery: bool | None = None
) -> Problem | None:
    """``orders``: the reply answers from order data, so dates and eligibility are checked.
    ``delivery`` (default: ``orders``): the customer asked about their own order, so no
    delivery date or estimate may be given that isn't in the order data."""
    if find_action_claim(sentence, facts):
        return Problem.ACTION_CLAIM
    if orders and find_eligibility_contradiction(sentence, facts):
        return Problem.ELIGIBILITY_CONTRADICTION
    if (orders if delivery is None else delivery) and find_delivery_guess(sentence, facts):
        return Problem.DELIVERY_GUESS
    return None


# --- Holding back risky sentences while streaming -----------------------------------------

_ACTION_WORDS = (
    r"forward|escalat|rais|creat|submit|initiat|process|approv|schedul|book|arrang|refund|"
    r"issu|send|sent|pass|regist|filed|assign|notif|inform|transfer|open|cancel|credit|logg|"
    r"contact|\bcall|get back|get in touch|reach out|follow up|look into|\bkar\b|\bkr\b|\bho\b|"
    r"\bhu[aie]\b|\bhog[ai]\b|\bhonge\b|bhej|darj|sampark|"
    r"फ़ॉरवर्ड|फॉरवर्ड|आगे|भेज|दर्ज|प्रोसेस|रिफंड|रिफ़ंड|शेड्यूल|बुक|अप्रूव|स्वीकृत|मंज़ूर|मंजूर|"
    r"रद्द|कैंसल|असाइन|सूचित|कर|हो"
)
_ORDER_WORDS = (
    r"\d|eligib|\bcan\b|sakt|skt|पात्र|सकत|arriv|reach|deliver|\beta\b|expect|estimat|soon|"
    r"short|tomorrow|tonight|today|week|\bday|hour|\baa\b|aay|aae|pahunch|pahuch|mil|jald|"
    rf"\bkal\b|parso|\baaj\b|\bdin\b|\bder\b|{_MONTH}|आ|पहुं|पहुँ|मिल|डिलीवर|जल्द|कल|परसों|आज|दिन"
)
ACTION_TRIGGER = re.compile(_ACTION_WORDS, re.IGNORECASE)
ORDER_TRIGGER = re.compile(rf"{_ACTION_WORDS}|{_ORDER_WORDS}", re.IGNORECASE)
# Triggers of more than one word ("get back") may start before the text already shown.
_TRIGGER_LOOKBACK = 16

_SENTENCE_END = re.compile(r"[.!?।]+[\"')\]]*(?:\s+|$)|\n+")


def split_sentences(text: str) -> list[str]:
    parts, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        parts.append(text[start : match.end()])
        start = match.end()
    if start < len(text):
        parts.append(text[start:])
    return [part for part in parts if part.strip()]


class SentenceGate:
    """Streams text as it arrives, except that each sentence is held back from its first
    risky word (``trigger``) until it ends and passes ``check``. A risky word split across
    chunks may show its first part; the reply that is saved is always the checked one.
    After a failed check nothing more is shown and ``problem`` says why."""

    def __init__(self, check: Callable[[str], Problem | None], trigger: re.Pattern[str]):
        self._check = check
        self._trigger = trigger
        self._sentence = ""
        self._shown = 0
        self._holding = False
        self.problem: Problem | None = None
        # The start of the failed sentence, shown before its risky word arrived.
        self.shown_of_failed = ""

    def feed(self, text: str) -> str:
        if self.problem is not None:
            return ""
        self._sentence += text
        out: list[str] = []
        while (end := self._end()) is not None:
            complete, self._sentence = self._sentence[:end], self._sentence[end:]
            if not self._pass(complete):
                self.shown_of_failed = complete[: self._shown]
                return "".join(out)
            out.append(complete[self._shown :])
            self._shown, self._holding = 0, False
        if not self._holding:
            start = max(0, self._shown - _TRIGGER_LOOKBACK)
            trigger = self._trigger.search(self._sentence, start)
            if trigger is not None and trigger.end() <= self._shown:
                trigger = self._trigger.search(self._sentence, self._shown)
            if trigger is not None:
                self._holding = True
                limit = trigger.start()
            else:
                limit = len(self._sentence)
            if limit > self._shown:
                out.append(self._sentence[self._shown : limit])
                self._shown = limit
        return "".join(out)

    def flush(self) -> str:
        """The rest of the reply, once the model has finished."""
        if self.problem is not None or not self._sentence:
            return ""
        rest, self._sentence = self._sentence, ""
        shown, self._shown, self._holding = self._shown, 0, False
        if self._pass(rest):
            return rest[shown:]
        self.shown_of_failed = rest[:shown]
        return ""

    def _end(self) -> int | None:
        for match in _SENTENCE_END.finditer(self._sentence):
            if match.end() < len(self._sentence) or match.group().strip() != match.group():
                return match.end()
        return None

    def _pass(self, sentence: str) -> bool:
        if sentence.strip():
            self.problem = self._check(sentence)
        return self.problem is None


# --- Replies written by code --------------------------------------------------------------

_STATUS_LABELS = {
    Language.HINGLISH: {
        "placed": "place ho chuka hai, abhi pack nahi hua",
        "packed": "pack ho chuka hai, ship hona baaki hai",
        "shipped": "ship ho chuka hai",
        "out_for_delivery": "out for delivery hai",
        "delivered": "deliver ho chuka hai",
        "cancelled": "cancel ho chuka hai",
    },
    Language.HINDI: {
        "placed": "प्लेस हो चुका है, अभी पैक नहीं हुआ",
        "packed": "पैक हो चुका है, शिप होना बाकी है",
        "shipped": "शिप हो चुका है",
        "out_for_delivery": "डिलीवरी के लिए निकल चुका है",
        "delivered": "डिलीवर हो चुका है",
        "cancelled": "रद्द हो चुका है",
    },
}
_STEP_DATES = {
    "placed": "placed_on",
    "packed": "packed_on",
    "shipped": "shipped_on",
    "out_for_delivery": "out_for_delivery_on",
    "delivered": "delivered_on",
    "cancelled": "cancelled_on",
}
DATE_UNAVAILABLE = {
    Language.ENGLISH: (
        "The expected delivery date isn't available in our records, so I can't say when "
        "it will arrive."
    ),
    Language.HINGLISH: (
        "Expected delivery date hamare records mein available nahi hai, isliye main andaza "
        "nahi lagana chahta."
    ),
    Language.HINDI: (
        "अनुमानित डिलीवरी तारीख हमारे रिकॉर्ड में उपलब्ध नहीं है, इसलिए मैं अंदाज़ा नहीं लगाना चाहता।"
    ),
}
_IN_TRANSIT = frozenset({"placed", "packed", "shipped", "out_for_delivery"})


def _order_sentence(order: dict[str, Any], language: Language) -> str:
    number, status = order["order_number"], order.get("status", "")
    since = order.get(_STEP_DATES.get(status, ""))
    if language is Language.ENGLISH:
        label = order.get("status_label") or status.replace("_", " ")
        if status in ("delivered", "cancelled") and since:
            return f"Order {number} was {status} on {since}."
        return f"Order {number} is {label}" + (f" (since {since})." if since else ".")
    label = _STATUS_LABELS[language].get(status, status)
    if language is Language.HINGLISH:
        return f"Order {number} {label}" + (f" ({since} se)." if since else ".")
    return f"ऑर्डर {number} {label}" + (f" ({since} से)।" if since else "।")


def delivery_reply(facts: Facts, language: Language) -> str:
    """What the order data says about the latest order looked up, and no more."""
    if not facts.orders:
        return DATE_UNAVAILABLE[language]
    order = list(facts.orders.values())[-1]
    sentence = _order_sentence(order, language)
    if order.get("status") in _IN_TRANSIT:
        return f"{sentence} {DATE_UNAVAILABLE[language]}"
    return sentence


_TYPE_HI = {"return": "रिटर्न", "exchange": "एक्सचेंज"}


def request_sentence(existing: dict[str, Any], language: Language) -> str:
    order, number = existing["order_number"], existing["item_number"]
    name, kind = existing["name"], existing["type"]
    approved = existing["status"] == "approved"
    if language is Language.HINGLISH:
        state = (
            "pehle se approve ho chuki hai"
            if approved
            else "pehle se pending hai aur support agent ke decision ka intezaar hai"
        )
        return (
            f"{order} ke item {number} ({name}) ki {kind} request {state}, "
            "isliye nayi request nahi ban sakti."
        )
    if language is Language.HINDI:
        state = "पहले से स्वीकृत हो चुकी है" if approved else "पहले से लंबित है और सपोर्ट एजेंट के फ़ैसले का इंतज़ार है"
        return (
            f"{order} के आइटम {number} ({name}) की {_TYPE_HI.get(kind, kind)} रिक्वेस्ट "
            f"{state}, इसलिए नई रिक्वेस्ट नहीं बन सकती।"
        )
    state = (
        f"an approved {kind} request"
        if approved
        else f"a {kind} request waiting for a support agent's decision"
    )
    return f"Item {number} of {order} ({name}) already has {state}, so a new one can't be made."


_STATUS_WORDS = {
    "approved": re.compile(r"approv|स्वीकृत|मंज़ूर|मंजूर|अप्रूव"),
    "pending": re.compile(
        r"pending|waiting|awaiting|under review|intezaar|intezar|baaki|"
        r"लंबित|पेंडिंग|इंतज़ार|इंतजार"
    ),
}


def missing_statuses(text: str, facts: Facts) -> list[dict[str, Any]]:
    """Existing requests whose status the reply doesn't mention."""
    lowered = normalize(text)
    missing = []
    for existing in facts.existing:
        words = _STATUS_WORDS.get(existing.get("status") or "")
        if words is not None and not words.search(lowered) and existing not in missing:
            missing.append(existing)
    return missing


_REASONS = {
    Language.HINGLISH: {
        "order_cancelled": "order cancel ho chuka hai, isliye return karne ko kuch nahi hai",
        "not_delivered_yet": "order abhi deliver nahi hua; return delivery ke baad hota hai",
        "non_returnable_category": "hygiene ki wajah se innerwear return ya exchange nahi hota",
        "return_window_closed": (
            f"delivery ke baad ki {RETURN_WINDOW_DAYS} din ki return window band ho chuki hai"
        ),
        "size_not_offered": "yeh product us size mein nahi aata",
        "same_size": "yeh wahi size hai jo order kiya gaya tha",
        "size_out_of_stock": "woh size stock mein nahi hai; refund ke liye return ho sakta hai",
    },
    Language.HINDI: {
        "order_cancelled": "ऑर्डर रद्द हो चुका है, इसलिए लौटाने को कुछ नहीं है",
        "not_delivered_yet": "ऑर्डर अभी डिलीवर नहीं हुआ; रिटर्न डिलीवरी के बाद ही हो सकता है",
        "non_returnable_category": "स्वच्छता के कारण इनरवियर का रिटर्न या एक्सचेंज नहीं होता",
        "return_window_closed": (
            f"डिलीवरी के बाद की {RETURN_WINDOW_DAYS} दिन की रिटर्न अवधि खत्म हो चुकी है"
        ),
        "size_not_offered": "यह प्रोडक्ट उस साइज़ में नहीं आता",
        "same_size": "यह वही साइज़ है जो ऑर्डर किया गया था",
        "size_out_of_stock": "वह साइज़ स्टॉक में नहीं है; आइटम रिफ़ंड के लिए लौटाया जा सकता है",
    },
}


def eligibility_reply(facts: Facts, language: Language) -> str:
    """Code's own decision for each item checked, in place of a reply that contradicted it."""
    sentences = []
    existing = {(e["order_number"], e["item_number"]): e for e in facts.existing}
    for item in facts.eligibility:
        key = (item.get("order_number"), item.get("item_number"))
        if key in existing:
            sentences.append(request_sentence(existing[key], language))
            continue
        number, name, reason = item.get("item_number"), item.get("name"), item.get("reason")
        if language is Language.ENGLISH:
            kind = "exchanged" if item.get("request") == "exchange" else "returned"
            sentences.append(f"Item {number} ({name}) can't be {kind}: {item.get('explanation')}")
            continue
        because = _REASONS[language].get(reason, reason)
        if language is Language.HINGLISH:
            sentences.append(f"Item {number} ({name}): {because}.")
        else:
            sentences.append(f"आइटम {number} ({name}): {because}।")
    return " ".join(sentences)
