"""The two chunking strategies being compared, and re-chunking the evaluation database.

- ``headings`` (what the app uses): sections split at headings, packed sentence by
  sentence, each chunk starting with its heading path, 24 tokens of overlap.
- ``fixed``: the common baseline. The document's text as one stream of words, cut into
  windows of the same 128-token limit with the same overlap, ignoring headings and
  sentence ends.
"""

import uuid
from collections.abc import Callable
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.documents import DocumentKind, DocumentStatus
from app.core.storage import LocalFileStorage
from app.llm.embeddings import Embedder
from app.models import Chunk, Document
from app.repositories import documents as documents_repo
from app.services.chunking import DEFAULT_OVERLAP_TOKENS, ChunkDraft, chunk_document
from app.services.document_parsing import PageText, extract_text

Strategy = Literal["headings", "fixed"]
STRATEGIES: tuple[Strategy, ...] = ("headings", "fixed")


def fixed_windows(
    pages: list[PageText],
    *,
    count_tokens: Callable[[str], int],
    max_tokens: int,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[ChunkDraft]:
    words = [(word, page.page) for page in pages for word in page.text.split()]
    drafts: list[ChunkDraft] = []
    start = 0
    while start < len(words):
        end = start + 1
        while end < len(words) and count_tokens(_join(words[start : end + 1])) <= max_tokens:
            end += 1
        content = _join(words[start:end])
        drafts.append(
            ChunkDraft(
                content=content,
                heading=None,
                page=words[start][1],
                token_count=count_tokens(content),
            )
        )
        if end >= len(words):
            break
        # Step back over roughly overlap_tokens of the window's tail, always moving on.
        back = end
        while back - 1 > start + 1 and count_tokens(_join(words[back - 1 : end])) <= overlap_tokens:
            back -= 1
        start = max(back, start + 1)
    return drafts


def _join(words: list[tuple[str, int | None]]) -> str:
    return " ".join(word for word, _ in words)


def chunk(strategy: Strategy, kind: DocumentKind, pages: list[PageText], embedder: Embedder):
    if strategy == "headings":
        return chunk_document(
            kind, pages, count_tokens=embedder.count_tokens, max_tokens=embedder.max_tokens
        )
    return fixed_windows(pages, count_tokens=embedder.count_tokens, max_tokens=embedder.max_tokens)


async def rechunk_tenant(
    session: AsyncSession,
    storage: LocalFileStorage,
    embedder: Embedder,
    tenant_id: uuid.UUID,
    strategy: Strategy,
) -> int:
    """Replaces every document's chunks for one tenant with ``strategy``'s. Returns the
    number of chunks written."""
    rows = await session.scalars(
        select(Document).where(Document.tenant_id == tenant_id).order_by(Document.created_at)
    )
    total = 0
    for document in list(rows):
        pages = extract_text(DocumentKind(document.kind), storage.read(document.storage_key))
        drafts: list[ChunkDraft] = []
        for draft in chunk(strategy, DocumentKind(document.kind), pages, embedder):
            if all(draft.content != kept.content for kept in drafts):
                drafts.append(draft)
        vectors = embedder.embed([d.content for d in drafts])
        await documents_repo.delete_chunks(session, tenant_id, document.id)
        session.add_all(
            Chunk(
                tenant_id=tenant_id,
                document_id=document.id,
                position=position,
                heading=draft.heading,
                page=draft.page,
                token_count=draft.token_count,
                content=draft.content,
                embedding=vector,
            )
            for position, (draft, vector) in enumerate(zip(drafts, vectors, strict=True))
        )
        document.status = DocumentStatus.READY.value
        document.chunk_count = len(drafts)
        document.error = None
        total += len(drafts)
    await session.commit()
    return total
