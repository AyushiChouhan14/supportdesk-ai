import pytest

from app.llm.formatting import TextCleaner, clean_text
from app.llm.prompts import cited_numbers

REPLY = "Innerwear is **not returnable**【1】. Refunds take ***5 to 7 days***【 2 】【3】."
CLEAN = "Innerwear is not returnable[1]. Refunds take 5 to 7 days[2][3]."


def stream(chunks: list[str]) -> list[str]:
    cleaner = TextCleaner()
    return [cleaner.feed(chunk) for chunk in chunks] + [cleaner.flush()]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (REPLY, CLEAN),
        ("Free shipping over ₹999【1】【2】.", "Free shipping over ₹999[1][2]."),
        ("Already [1] stays [1].", "Already [1] stays [1]."),
        ("**Note:** returns are free.", "Note: returns are free."),
        ("Full-width digits【１】.", "Full-width digits[1]."),
        # Not citations: left as written.
        ("【Note】 and 【123】 and 【】", "【Note】 and 【123】 and 【】"),
        ("A single * or an *italic* word stays.", "A single * or an *italic* word stays."),
    ],
)
def test_clean_text(text: str, expected: str) -> None:
    assert clean_text(text) == expected


@pytest.mark.parametrize("cut", range(1, len(REPLY)))
def test_a_marker_split_across_two_chunks_is_still_cleaned(cut: int) -> None:
    assert "".join(stream([REPLY[:cut], REPLY[cut:]])) == CLEAN


def test_one_character_per_chunk_is_cleaned() -> None:
    pieces = stream(list(REPLY))
    assert "".join(pieces) == CLEAN
    assert not any("【" in p or "】" in p or "*" in p for p in pieces)


def test_an_unfinished_marker_is_held_then_released_unchanged() -> None:
    cleaner = TextCleaner()
    assert cleaner.feed("Size chart 【") == "Size chart "
    assert cleaner.feed("1") == ""
    assert cleaner.feed("a】 here *") == "【1a】 here "
    assert cleaner.flush() == "*"
    assert cleaner.flush() == ""


def test_text_without_markers_streams_straight_through() -> None:
    assert stream(["Returns ", "are free ", "[1]."]) == ["Returns ", "are free ", "[1].", ""]


def test_cleaned_citations_count_as_citations() -> None:
    assert cited_numbers(clean_text(REPLY), available=2) == [1, 2]
