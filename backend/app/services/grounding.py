"""Checks a documents answer, sentence by sentence, against the sources it was given.

- Citations: a sentence that cites a source number that wasn't sent (``[9]`` when six
  sources were sent) fails. A customer message can fake a source; this is how it shows.
- Numbers: every number a sentence states must appear in the sources it cites, or in any
  source sent when it cites none, or in the customer's own question. Numbers are compared
  as values: Devanagari digits, number words (English, Hindi, Hinglish), thousands
  separators, currency and ranges ("5-7", "5 se 7") are read the same way on both sides.
  Day and week counts are interchangeable ("14 days" supports "two weeks"), and a month
  name in a source supports its number in a date ("28/12" for "28 December").
- Dates from code: a last-return day computed from a delivery date in the question (when a
  cited source states the return window), or a date already in this turn's tool results,
  may be stated only as that same full date. Its day, month or year is not allowed as a
  standalone number, so "24 days" stays blocked even when 24 March is a known date.

Citation markers and list numbering ("1. Pack the item") aren't claims. Ambiguous number
words ("one", "ek", "do", "दो") only count before a unit ("do din"), since they are also
ordinary words.

This catches invented figures and fake sources, not false statements without a number:
see the limits in docs/chat-and-retrieval.md.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from app.core.returns import RETURN_WINDOW_DAYS, STORE_TIMEZONE, last_return_date
from app.services.reply_guard import ACTION_TRIGGER, MONTHS, ORDER_TRIGGER, Problem

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUKTA = "\u093c"
_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
                         "\u2014": "-", "\u2212": "-", "\u00a0": " "})  # fmt: skip
_LETTER = r"a-z\u0900-\u0963\u0971-\u097f"  # Latin and Devanagari letters, not digits or ।

_WORDS = {
    # English
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
    # Hinglish
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "paach": 5,
    "chhe": 6, "che": 6, "chhah": 6, "saat": 7, "aath": 8, "aat": 8, "nau": 9, "das": 10,
    "gyarah": 11, "gyaarah": 11, "barah": 12, "baarah": 12, "terah": 13, "chaudah": 14,
    "chaudha": 14, "chodah": 14, "pandrah": 15, "pandra": 15, "solah": 16, "satrah": 17,
    "atharah": 18, "athaarah": 18, "unnis": 19, "unnees": 19, "bees": 20, "tees": 30,
    "chalis": 40, "chaalis": 40, "pachas": 50, "pachaas": 50, "saath": 60, "sau": 100,
    "hazaar": 1000, "hazar": 1000,
    # Hindi (nukta removed before matching)
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "छह": 6, "छः": 6, "छै": 6,
    "सात": 7, "आठ": 8, "नौ": 9, "दस": 10, "ग्यारह": 11, "बारह": 12, "तेरह": 13, "चौदह": 14,
    "पंद्रह": 15, "पन्द्रह": 15, "सोलह": 16, "सत्रह": 17, "अठारह": 18, "उन्नीस": 19, "बीस": 20,
    "पच्चीस": 25, "तीस": 30, "चालीस": 40, "पचास": 50, "साठ": 60, "नब्बे": 90, "सौ": 100,
    "हजार": 1000,
}  # fmt: skip
# Also everyday words ("this one", "do not", "saath mein" = together): numbers only before
# a unit.
_AMBIGUOUS = frozenset(
    {"one", "ek", "do", "teen", "che", "chhe", "nau", "das", "bees", "saath", "एक", "दो"}
)
_MULTIPLIERS = {"hundred": 100, "thousand": 1000, "lakh": 100_000, "sau": 100,
                "hazaar": 1000, "hazar": 1000, "सौ": 100, "हजार": 1000, "लाख": 100_000}  # fmt: skip
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_ONES = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")

_DAY_UNITS = r"days?|din|dino|dinon|दिन|दिनों|दिवस|कार्यदिवस"
_WEEK_UNITS = r"weeks?|hafte|hafta|hafton|हफ्ते|हफ्ता|हफ्तों|सप्ताह"
_HOUR_UNITS = r"hours?|hrs?|ghante|ghanta|ghanton|घंटे|घंटा|घंटों"
_UNITS = (
    rf"{_DAY_UNITS}|{_WEEK_UNITS}|{_HOUR_UNITS}|months?|years?|minutes?|mins?|rupees?|rs|"
    r"percent|mahine|mahina|mahino|saal|rupaye|rupay|rupiya|महीने|महीना|महीनों|साल|वर्ष|मिनट|"
    r"रुपये|रुपए|रुपया|प्रतिशत"
)
_QUALIFIER = r"(?:(?:business|working|calendar|more|extra|kaam ke|कार्य|कामकाजी)\s+)?"
_BEFORE_UNIT = re.compile(rf"\s*-?\s*{_QUALIFIER}(?:{_UNITS})(?![{_LETTER}])")

_by_length = sorted(_WORDS, key=len, reverse=True)
_NUMBER_WORD = re.compile(
    rf"(?<![{_LETTER}])(?:(?P<tens>{'|'.join(_TENS)})[- ](?P<ones>{'|'.join(_ONES)})|"
    rf"(?P<word>{'|'.join(_by_length)}))"
    rf"(?:[- ](?P<mult>{'|'.join(_MULTIPLIERS)}))?(?![{_LETTER}])"
)
_NUMBER = re.compile(r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_CITATION = re.compile(r"\[\s*(\d{1,3}(?:\s*[,-]\s*\d{1,3})*)\s*\]|【\s*(\d{1,3})[^】]*】")
_LIST_NUMBER = re.compile(r"(?m)(?:^|(?<=[:;]))[ \t]*\(?\d{1,2}[.)](?=\s|$)")
# "may" is left out: "items may be exchanged" names no month.
_month_names = sorted((m for m in MONTHS if m != "may"), key=len, reverse=True)
_MONTH_NAME = re.compile(rf"(?<![{_LETTER}])({'|'.join(_month_names)})(?![{_LETTER}])")
_COUNTED = re.compile(
    rf"(?P<n>\d+)\s*-?\s*{_QUALIFIER}(?P<unit>{_DAY_UNITS}|{_WEEK_UNITS}|{_HOUR_UNITS})"
    rf"(?![{_LETTER}])"
)

# Holds a sentence back from its first digit, citation bracket or number word.
_NUMBER_TRIGGER = (
    r"\d|\[|【|"
    rf"(?<![{_LETTER}])(?:{'|'.join([*_by_length, *_MULTIPLIERS])})(?![{_LETTER}])"
)
DOCUMENT_TRIGGER = re.compile(rf"{ACTION_TRIGGER.pattern}|{_NUMBER_TRIGGER}", re.IGNORECASE)
DOCUMENT_ORDER_TRIGGER = re.compile(rf"{ORDER_TRIGGER.pattern}|{_NUMBER_TRIGGER}", re.IGNORECASE)


def _prepare(text: str) -> str:
    text = text.translate(_DEVANAGARI_DIGITS).translate(_DASHES).replace(_NUKTA, "")
    return text.lower()


def citations(text: str) -> list[int]:
    """Every source number cited, in order, including invented ones. ``[1-3]`` is 1, 2, 3."""
    found: list[int] = []
    for match in _CITATION.finditer(_prepare(text)):
        for part in re.split(r"\s*,\s*", match.group(1) or match.group(2)):
            low, _, high = part.partition("-")
            start = int(low)
            end = int(high) if high else start
            found.extend(range(start, min(end, start + 20) + 1) if end >= start else [start])
    return found


def _canonical(number: str) -> str:
    whole, _, fraction = number.replace(",", "").partition(".")
    fraction = fraction.rstrip("0")
    return f"{int(whole)}.{fraction}" if fraction else str(int(whole))


def _words_to_digits(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        if match.group("tens"):
            value = _WORDS[match.group("tens")] + _WORDS[match.group("ones")]
        else:
            word = match.group("word")
            if word in _AMBIGUOUS and not match.group("mult"):
                if not _BEFORE_UNIT.match(text, match.end()):
                    return match.group(0)
            value = _WORDS[word]
        if match.group("mult"):
            value *= _MULTIPLIERS[match.group("mult")]
        return str(value)

    return _NUMBER_WORD.sub(replace, text)


def _claim_text(text: str) -> str:
    """Lower-cased text with digits in ASCII, number words as digits, and without
    citation markers or list numbering."""
    text = _prepare(text)
    text = _CITATION.sub(" ", text)
    text = _LIST_NUMBER.sub(" ", text)
    return _words_to_digits(text)


def numbers(text: str) -> set[str]:
    """The numbers a text states, as canonical values ("1,499.00" is "1499")."""
    return {_canonical(m.group(0)) for m in _NUMBER.finditer(_claim_text(text))}


def supported_numbers(text: str) -> frozenset[str]:
    """The numbers a source supports: what it states, plus the same day, week and hour
    counts in the other units, and the number of each month it names."""
    claim_text = _claim_text(text)
    found = {_canonical(m.group(0)) for m in _NUMBER.finditer(claim_text)}
    for match in _COUNTED.finditer(claim_text):
        n, unit = int(match.group("n")), match.group("unit")
        if re.fullmatch(_DAY_UNITS, unit):
            found.add(str(n * 24))
            if n % 7 == 0:
                found.add(str(n // 7))
        elif re.fullmatch(_WEEK_UNITS, unit):
            found.add(str(n * 7))
        elif n % 24 == 0:
            found.add(str(n // 24))
    for match in _MONTH_NAME.finditer(claim_text):
        found.add(str(MONTHS[match.group(1)]))
    return frozenset(found)


# Full dates only: a year is required so a day or year cannot leak in as a bare number.
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_month_alt = "|".join(sorted(MONTHS, key=len, reverse=True))
_DAY_MONTH_YEAR = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_month_alt})\s*,?\s*(\d{{4}})(?!\d)"
)
_MONTH_DAY_YEAR = re.compile(
    rf"(?<![{_LETTER}])({_month_alt})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s*(\d{{4}})(?!\d)"
)
_SLASHED_YEAR = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{2,4})(?!\d)")
# Question dates may omit the year; the store's current year (or the previous one) is used.
_DAY_MONTH = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_month_alt})(?![{_LETTER}\d])"
)
_MONTH_DAY = re.compile(rf"(?<![{_LETTER}])({_month_alt})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d)")
_SLASHED = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?(?!\d)")


def _as_date(year: int, month: int, day: int) -> date | None:
    if year < 100:
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _infer_year(month: int, day: int, today: date) -> int | None:
    """Year for a date written without one. A day more than two months ahead is last year."""
    try:
        candidate = date(today.year, month, day)
    except ValueError:
        return None
    if candidate > today + timedelta(days=60):
        return today.year - 1
    return today.year


def full_dates(text: str) -> list[tuple[date, int, int]]:
    """Each full date in ``text`` (year required) with its span in ``_claim_text``."""
    claim = _claim_text(text)
    found: list[tuple[date, int, int]] = []
    seen: set[tuple[int, int]] = set()

    def add(parsed: date | None, start: int, end: int) -> None:
        if parsed is None or (start, end) in seen:
            return
        seen.add((start, end))
        found.append((parsed, start, end))

    for match in _ISO_DATE.finditer(claim):
        add(
            _as_date(int(match.group(1)), int(match.group(2)), int(match.group(3))),
            match.start(),
            match.end(),
        )
    for match in _DAY_MONTH_YEAR.finditer(claim):
        add(
            _as_date(int(match.group(3)), MONTHS[match.group(2)], int(match.group(1))),
            match.start(),
            match.end(),
        )
    for match in _MONTH_DAY_YEAR.finditer(claim):
        add(
            _as_date(int(match.group(3)), MONTHS[match.group(1)], int(match.group(2))),
            match.start(),
            match.end(),
        )
    for match in _SLASHED_YEAR.finditer(claim):
        day, month = int(match.group(1)), int(match.group(2))  # day first, as in India
        add(_as_date(int(match.group(3)), month, day), match.start(), match.end())
    return found


def question_dates(text: str, today: date) -> list[date]:
    """Calendar dates named in the customer's question, with a year filled in if needed."""
    claim = _claim_text(text)
    found: list[date] = []
    seen: set[date] = set()
    covered = [(start, end) for _, start, end in full_dates(text)]

    def add(parsed: date | None) -> None:
        if parsed is not None and parsed not in seen:
            seen.add(parsed)
            found.append(parsed)

    def inside_full_date(start: int, end: int) -> bool:
        return any(low <= start and end <= high for low, high in covered)

    for parsed, _, _ in full_dates(text):
        add(parsed)
    for match in _DAY_MONTH.finditer(claim):
        if inside_full_date(match.start(), match.end()):
            continue
        month, day = MONTHS[match.group(2)], int(match.group(1))
        year = _infer_year(month, day, today)
        if year is not None:
            add(_as_date(year, month, day))
    for match in _MONTH_DAY.finditer(claim):
        if inside_full_date(match.start(), match.end()):
            continue
        month, day = MONTHS[match.group(1)], int(match.group(2))
        year = _infer_year(month, day, today)
        if year is not None:
            add(_as_date(year, month, day))
    for match in _SLASHED.finditer(claim):
        if inside_full_date(match.start(), match.end()):
            continue
        day, month = int(match.group(1)), int(match.group(2))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        if match.group(3):
            add(_as_date(int(match.group(3)), month, day))
        else:
            year = _infer_year(month, day, today)
            if year is not None:
                add(_as_date(year, month, day))
    return found


def computed_return_dates(sources: Sequence[str], question: str, today: date) -> frozenset[date]:
    """Last return days for delivery dates in the question, when a source states the window."""
    window = str(RETURN_WINDOW_DAYS)
    if not any(window in supported_numbers(source) for source in sources):
        return frozenset()
    found: set[date] = set()
    for delivered in question_dates(question, today):
        delivered_at = datetime(
            delivered.year, delivered.month, delivered.day, tzinfo=STORE_TIMEZONE
        )
        found.add(last_return_date(delivered_at))
    return frozenset(found)


def _store_today() -> date:
    return datetime.now(STORE_TIMEZONE).date()


@dataclass(frozen=True)
class Grounding:
    """What a documents answer may state: the numbers of each source sent (numbered from
    1) and of the customer's question, plus full dates produced by code."""

    sources: tuple[frozenset[str], ...]
    question: frozenset[str]
    source_texts: tuple[str, ...] = ()
    question_text: str = ""
    tool_dates: frozenset[date] = frozenset()
    today: date | None = None

    @classmethod
    def build(
        cls,
        sources: Sequence[str],
        question: str,
        *,
        dates: Iterable[date] = (),
        today: date | None = None,
    ) -> "Grounding":
        return cls(
            tuple(supported_numbers(s) for s in sources),
            frozenset(numbers(question)),
            tuple(sources),
            question,
            frozenset(dates),
            today or _store_today(),
        )

    def allowed(self, cited: Iterable[int]) -> frozenset[str]:
        chosen = list(cited) or range(1, len(self.sources) + 1)
        return frozenset().union(*(self.sources[n - 1] for n in chosen)) | self.question

    def allowed_dates(self, cited: Iterable[int]) -> frozenset[date]:
        chosen = list(cited) or range(1, len(self.source_texts) + 1)
        texts = [self.source_texts[n - 1] for n in chosen]
        today = self.today or _store_today()
        return self.tool_dates | computed_return_dates(texts, self.question_text, today)


@dataclass(frozen=True)
class Ungrounded:
    problem: Problem
    reason: str
    count: int  # citations or numbers that failed
    cited: tuple[int, ...]

    def log_fields(self, sources_sent: int) -> dict[str, Any]:
        """For the log: what failed and how often, never the text or the numbers."""
        return {"reason": self.reason, "count": self.count, "cited": list(self.cited),
                "sources_sent": sources_sent}  # fmt: skip


def check_grounding(sentence: str, grounding: Grounding) -> Ungrounded | None:
    cited = citations(sentence)
    sent = len(grounding.sources)
    unknown = [n for n in cited if not 1 <= n <= sent]
    if unknown:
        return Ungrounded(Problem.UNKNOWN_SOURCE, "cites_unsent_source", len(unknown), tuple(cited))
    allowed = grounding.allowed(cited)
    allowed_dates = grounding.allowed_dates(cited)
    claim = _claim_text(sentence)
    date_spans = [
        (start, end) for parsed, start, end in full_dates(sentence) if parsed in allowed_dates
    ]
    missing: set[str] = set()
    for match in _NUMBER.finditer(claim):
        value = _canonical(match.group(0))
        if value in allowed:
            continue
        if any(start <= match.start() and match.end() <= end for start, end in date_spans):
            continue
        missing.add(value)
    if not missing:
        return None
    reason = "number_not_in_cited_sources" if cited else "number_not_in_sources"
    return Ungrounded(Problem.UNSUPPORTED_NUMBER, reason, len(missing), tuple(cited))
