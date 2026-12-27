"""Split extracted text into heading-scoped, overlapping chunks that fit the embedder.

Each chunk starts with its heading path (for example "Returns > Innerwear") so it makes
sense on its own, and is guaranteed to be at most ``max_tokens`` long as counted by the
embedder's own tokenizer, because the model silently truncates longer input.
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from app.core.documents import DocumentKind
from app.services.document_parsing import PageText

CountTokens = Callable[[str], int]

DEFAULT_OVERLAP_TOKENS = 24
# Below this many estimated tokens from the limit we trust the estimate; closer to the
# limit we re-tokenize the whole candidate, since subword counts aren't exactly additive.
_ESTIMATE_MARGIN = 8

_ATX = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_SETEXT = re.compile(r"^(=+|-+)\s*$")
_FENCE = re.compile(r"^(```|~~~)")
_NUMBERED = re.compile(r"^(\d+(?:\.\d+)*)[.)]?\s+\S")
_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+")


@dataclass(frozen=True)
class ChunkDraft:
    content: str
    heading: str | None
    page: int | None
    token_count: int


@dataclass(frozen=True)
class _Unit:
    text: str
    page: int | None
    line: int


@dataclass
class _Section:
    heading: str | None
    units: list[_Unit]


def _plain_heading(line: str) -> int | None:
    """Heading level for PDF and text lines that look like titles, else None."""
    if len(line) > 80 or line[-1] in ".,;:!?।":
        return None
    numbered = _NUMBERED.match(line)
    if numbered and len(line.split()) <= 10:
        return numbered.group(1).count(".") + 1
    letters = [ch for ch in line if ch.isalpha()]
    if len(letters) >= 3 and line.upper() == line and any(ch.isupper() for ch in letters):
        return 1
    return None


def _sections(kind: DocumentKind, pages: list[PageText]) -> list[_Section]:
    sections: list[_Section] = [_Section(heading=None, units=[])]
    stack: list[tuple[int, str]] = []
    line_number = 0
    in_fence = False
    previous_blank = True

    def open_section(level: int, title: str) -> None:
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        sections.append(_Section(heading=" > ".join(t for _, t in stack), units=[]))

    for page in pages:
        lines = page.text.split("\n")
        previous_blank = True  # a new page starts a new block
        for index, raw in enumerate(lines):
            line = raw.strip()
            if _FENCE.match(line):
                in_fence = not in_fence
                continue
            if not line:
                previous_blank = True
                continue

            level: int | None = None
            title = line
            if not in_fence:
                atx = _ATX.match(line)
                following = lines[index + 1].strip() if index + 1 < len(lines) else ""
                if atx:
                    level, title = len(atx.group(1)), atx.group(2).strip()
                elif (
                    kind is not DocumentKind.PDF
                    and previous_blank
                    and _SETEXT.match(following)
                    and len(following) >= 3
                ):
                    level = 1 if following.startswith("=") else 2
                elif kind is not DocumentKind.MARKDOWN and previous_blank:
                    level = _plain_heading(line)
            if _SETEXT.match(line) and len(line) >= 3 and not in_fence:
                previous_blank = False
                continue  # underline of a setext heading, or a horizontal rule
            if level is not None:
                open_section(level, title)
                previous_blank = True
                continue

            previous_blank = False
            line_number += 1
            sentences = _SENTENCE_END.split(line) if not in_fence else [line]
            sections[-1].units.extend(
                _Unit(text=s.strip(), page=page.page, line=line_number)
                for s in sentences
                if s.strip()
            )

    return [section for section in sections if section.units]


class _Packer:
    def __init__(self, count_tokens: CountTokens, max_tokens: int, overlap_tokens: int) -> None:
        self.count = count_tokens
        self.max_tokens = max_tokens
        self.overlap_tokens = overlap_tokens
        self.special = count_tokens("")
        self._cost_cache: dict[str, int] = {}

    def cost(self, text: str) -> int:
        cached = self._cost_cache.get(text)
        if cached is None:
            cached = max(self.count(text) - self.special, 0)
            if len(self._cost_cache) < 50_000:
                self._cost_cache[text] = cached
        return cached

    @staticmethod
    def render(prefix: str, units: list[_Unit]) -> str:
        parts: list[str] = []
        for i, unit in enumerate(units):
            if i:
                parts.append(" " if unit.line == units[i - 1].line else "\n")
            parts.append(unit.text)
        return prefix + "".join(parts)

    def fits(self, prefix: str, units: list[_Unit]) -> bool:
        estimate = self.special + self.cost(prefix) + sum(self.cost(u.text) + 1 for u in units)
        if estimate <= self.max_tokens - _ESTIMATE_MARGIN:
            return True
        return self.count(self.render(prefix, units)) <= self.max_tokens

    def split_to_fit(self, prefix: str, unit: _Unit) -> list[_Unit]:
        """Splits one over-long sentence on words (or characters, for a giant word)."""
        pieces: list[_Unit] = []
        current = ""
        for word in unit.text.split():
            candidate = f"{current} {word}".strip()
            if self.fits(prefix, [_Unit(candidate, unit.page, unit.line)]):
                current = candidate
                continue
            if current:
                pieces.append(_Unit(current, unit.page, unit.line))
            current = word
            while not self.fits(prefix, [_Unit(current, unit.page, unit.line)]):
                cut = len(current) - 1
                while cut > 1 and not self.fits(
                    prefix, [_Unit(current[:cut], unit.page, unit.line)]
                ):
                    cut = max(1, cut * 3 // 4)
                pieces.append(_Unit(current[:cut], unit.page, unit.line))
                current = current[cut:]
        if current:
            pieces.append(_Unit(current, unit.page, unit.line))
        return pieces

    def overlap(self, units: list[_Unit]) -> list[_Unit]:
        """The tail of the previous chunk to repeat at the start of the next one."""
        if self.overlap_tokens <= 0 or not units:
            return []
        tail: list[_Unit] = []
        total = 0
        for unit in reversed(units):
            cost = self.cost(unit.text) + 1
            if total + cost > self.overlap_tokens:
                break
            tail.insert(0, unit)
            total += cost
        if tail:
            return tail
        words = units[-1].text.split()
        kept: list[str] = []
        for word in reversed(words):
            if self.cost(" ".join([word, *kept])) > self.overlap_tokens:
                break
            kept.insert(0, word)
        return [_Unit(" ".join(kept), units[-1].page, units[-1].line)] if kept else []

    def heading_prefix(self, heading: str | None) -> str:
        if not heading:
            return ""
        words = heading.split()
        while words and self.cost(" ".join(words)) > self.max_tokens // 3:
            words.pop()
        return f"{' '.join(words)}\n" if words else ""

    def pack(self, section: _Section) -> Iterator[ChunkDraft]:
        prefix = self.heading_prefix(section.heading)
        units: list[_Unit] = []
        carried = 0  # how many leading units repeat the previous chunk
        for unit in section.units:
            if not self.fits(prefix, [unit]):
                units_to_add = self.split_to_fit(prefix, unit)
            else:
                units_to_add = [unit]
            for piece in units_to_add:
                if self.fits(prefix, [*units, piece]):
                    units.append(piece)
                    continue
                if units:
                    yield self.emit(prefix, section.heading, units, carried)
                overlap = self.overlap(units)
                units, carried = [*overlap, piece], len(overlap)
                while len(units) > 1 and not self.fits(prefix, units):
                    units.pop(0)
                    carried = max(carried - 1, 0)
        if units:
            yield self.emit(prefix, section.heading, units, carried)

    def emit(
        self, prefix: str, heading: str | None, units: list[_Unit], carried: int
    ) -> ChunkDraft:
        content = self.render(prefix, units)
        tokens = self.count(content)
        if tokens > self.max_tokens:  # pragma: no cover - guarded by fits()
            raise AssertionError(f"chunk has {tokens} tokens, limit is {self.max_tokens}")
        # Cite the page where the chunk's new text starts, not the repeated overlap.
        page = units[min(carried, len(units) - 1)].page
        return ChunkDraft(content=content, heading=heading, page=page, token_count=tokens)


def chunk_document(
    kind: DocumentKind,
    pages: list[PageText],
    *,
    count_tokens: CountTokens,
    max_tokens: int,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[ChunkDraft]:
    packer = _Packer(count_tokens, max_tokens, min(overlap_tokens, max_tokens // 4))
    return [chunk for section in _sections(kind, pages) for chunk in packer.pack(section)]
