"""Tidies model text into the plain text the app shows and saves.

Some models cite as 【1】 instead of [1] and add markdown bold, despite the prompt.
Citations become [n], so they're counted and linked like any other, and bold markers
are removed (replies are shown as plain text, never rendered as markdown or HTML).
"""

import re

_CITATION = re.compile(r"【\s{0,2}(\d{1,2})\s{0,2}】")
_BOLD = re.compile(r"\*{2,}")
# The start of a marker that the next chunk may finish: 【, 【1, 【 12 , or asterisks.
_UNFINISHED = re.compile(r"(?:【\s{0,2}(?:\d{1,2}\s{0,2})?|\*+)$")


def clean_text(text: str) -> str:
    text = _CITATION.sub(lambda m: f"[{int(m.group(1))}]", text)
    return _BOLD.sub("", text)


class TextCleaner:
    """``clean_text`` for a stream: holds back a marker split across chunks until the
    next chunk shows whether it's complete. A lone 【 or * is released unchanged."""

    def __init__(self) -> None:
        self._pending = ""

    def feed(self, text: str) -> str:
        text = self._pending + text
        unfinished = _UNFINISHED.search(text)
        cut = unfinished.start() if unfinished else len(text)
        self._pending = text[cut:]
        return clean_text(text[:cut])

    def flush(self) -> str:
        """The held-back text, once the stream has ended."""
        rest, self._pending = self._pending, ""
        return clean_text(rest)
