import re

import pytest

from app.core.documents import DocumentKind
from app.llm.embeddings import EMBEDDING_MAX_TOKENS, FakeEmbedder
from app.services.chunking import chunk_document
from app.services.document_parsing import PageText, extract_text

EMBEDDER = FakeEmbedder()


def chunks_for(text: str, kind=DocumentKind.MARKDOWN, max_tokens=EMBEDDING_MAX_TOKENS, **kw):
    return chunk_document(
        kind,
        [PageText(page=None, text=text)],
        count_tokens=EMBEDDER.count_tokens,
        max_tokens=max_tokens,
        **kw,
    )


def sentences(count: int, prefix: str = "Sentence") -> str:
    return " ".join(f"{prefix} number {i} talks about returns and refunds." for i in range(count))


def test_sections_follow_markdown_headings_with_their_path() -> None:
    text = "# Returns\n\nIntro line.\n\n## Innerwear\n\nNot returnable.\n\n# Shipping\n\nFree."
    chunks = chunks_for(text)
    assert [(c.heading, c.content) for c in chunks] == [
        ("Returns", "Returns\nIntro line."),
        ("Returns > Innerwear", "Returns > Innerwear\nNot returnable."),
        ("Shipping", "Shipping\nFree."),
    ]


@pytest.mark.parametrize("max_tokens", [32, 64, 128])
def test_every_chunk_fits_the_token_limit(max_tokens) -> None:
    long_sentence = " ".join(["word"] * 500) + "."
    giant_word = "x" * 5000
    text = f"# Policy\n\n{sentences(80)}\n\n{long_sentence}\n\n{giant_word}"
    chunks = chunks_for(text, max_tokens=max_tokens)
    assert len(chunks) > 5
    for chunk in chunks:
        assert chunk.token_count == EMBEDDER.count_tokens(chunk.content)
        assert 0 < chunk.token_count <= max_tokens


def test_hindi_and_hinglish_text_fit_the_limit() -> None:
    hindi = "रिटर्न डिलीवरी के 14 दिनों के अंदर किया जा सकता है। " * 60
    hinglish = "Aap order ko 14 din ke andar return kar sakte ho. " * 60
    chunks = chunks_for(f"# वापसी नीति\n\n{hindi}\n\n# Hinglish\n\n{hinglish}")
    assert {c.heading for c in chunks} == {"वापसी नीति", "Hinglish"}
    assert all(c.token_count <= EMBEDDING_MAX_TOKENS for c in chunks)
    assert any("दिनों" in c.content for c in chunks)


def test_consecutive_chunks_in_a_section_overlap() -> None:
    chunks = chunks_for(f"# Policy\n\n{sentences(40)}", overlap_tokens=24)
    assert len(chunks) >= 3
    for previous, current in zip(chunks, chunks[1:], strict=False):
        previous_numbers = [int(n) for n in re.findall(r"number (\d+)", previous.content)]
        current_numbers = [int(n) for n in re.findall(r"number (\d+)", current.content)]
        repeated = sorted(set(previous_numbers) & set(current_numbers))
        # The next chunk opens with the last sentence(s) of the previous one, within budget.
        assert repeated and repeated[-1] == previous_numbers[-1]
        assert current_numbers[: len(repeated)] == repeated
        repeated_tokens = sum(
            EMBEDDER.count_tokens(f"Sentence number {n} talks about returns and refunds.") - 1
            for n in repeated
        )
        assert repeated_tokens <= 24


def test_no_overlap_across_sections() -> None:
    chunks = chunks_for(f"# A\n\n{sentences(30, 'Alpha')}\n\n# B\n\n{sentences(30, 'Beta')}")
    for chunk in chunks:
        if chunk.heading == "B":
            assert "Alpha" not in chunk.content


def test_every_sentence_is_kept() -> None:
    text = f"# Policy\n\n{sentences(50)}"
    combined = "\n".join(c.content for c in chunks_for(text))
    for i in range(50):
        assert f"Sentence number {i} talks" in combined


def test_without_overlap_text_is_not_repeated() -> None:
    chunks = chunks_for(f"# P\n\n{sentences(50)}", overlap_tokens=0)
    numbers = [int(n) for c in chunks for n in re.findall(r"number (\d+)", c.content)]
    assert numbers == list(range(50))


def test_tables_and_lists_keep_their_lines() -> None:
    text = "# Sizes\n\n| Size | Chest |\n| --- | --- |\n| S | 36 |\n| M | 38 |\n\n- one\n- two"
    (chunk,) = chunks_for(text)
    assert (
        chunk.content
        == "Sizes\n| Size | Chest |\n| --- | --- |\n| S | 36 |\n| M | 38 |\n- one\n- two"
    )


def test_hash_lines_inside_code_fences_are_not_headings() -> None:
    chunks = chunks_for("# Real\n\n```\n# not a heading\n```\n\nAfter.")
    assert {c.heading for c in chunks} == {"Real"}


def test_setext_headings_are_recognised() -> None:
    chunks = chunks_for("Returns\n=======\n\nWithin 14 days.\n\nInnerwear\n---------\n\nNo.")
    assert [c.heading for c in chunks] == ["Returns", "Returns > Innerwear"]


def test_plain_text_headings_are_detected_from_numbers_and_capitals() -> None:
    text = (
        "RETURN POLICY\n\nIntro sentence.\n\n"
        "1. Return window\n\nFourteen days.\n\n"
        "1.1 Innerwear\n\nNo."
    )
    chunks = chunks_for(text, kind=DocumentKind.TEXT)
    assert [c.heading for c in chunks] == [
        "RETURN POLICY",
        "1. Return window",
        "1. Return window > 1.1 Innerwear",
    ]


def test_markdown_does_not_guess_headings_from_capitals() -> None:
    chunks = chunks_for("NOTE\n\nSomething.")
    assert [c.heading for c in chunks] == [None]


def test_pdf_chunks_keep_their_page_number() -> None:
    pages = [PageText(page=1, text="RETURNS\n\nFirst page text."), PageText(2, "Second page.")]
    chunks = chunk_document(
        DocumentKind.PDF, pages, count_tokens=EMBEDDER.count_tokens, max_tokens=9
    )
    assert [c.page for c in chunks] == [1, 2]
    assert "text." in chunks[1].content  # overlap from page 1 doesn't change the cited page
    assert all(c.heading == "RETURNS" for c in chunks)


def test_very_long_headings_are_shortened_to_leave_room_for_text() -> None:
    heading = " ".join(["Heading"] * 200)
    chunks = chunks_for(f"# {heading}\n\nBody text.")
    assert chunks and all(c.token_count <= EMBEDDING_MAX_TOKENS for c in chunks)
    assert all("Body" in c.content for c in chunks)


def test_seeded_policies_chunk_within_the_limit() -> None:
    from app.db.seed import POLICIES, POLICY_DIR

    for _, filename in POLICIES:
        pages = extract_text(DocumentKind.MARKDOWN, (POLICY_DIR / filename).read_bytes())
        chunks = chunk_document(
            DocumentKind.MARKDOWN,
            pages,
            count_tokens=EMBEDDER.count_tokens,
            max_tokens=EMBEDDER.max_tokens,
        )
        assert chunks and all(c.heading for c in chunks[1:]), filename
        assert all(c.token_count <= EMBEDDING_MAX_TOKENS for c in chunks)


def test_chunking_is_deterministic() -> None:
    text = f"# P\n\n{sentences(40)}"
    assert chunks_for(text) == chunks_for(text)
