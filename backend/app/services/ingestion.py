"""Turns a stored upload into embedded chunks. Runs in the Celery worker.

Two short transactions wrap the slow part (parse, chunk, embed), so no row lock is held
while the model runs. The second transaction locks the document, replaces its chunks and
marks it ready, so running the same document twice never leaves duplicate chunks.
"""

import hashlib
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.documents import DocumentKind, DocumentStatus
from app.core.storage import Storage
from app.llm.embeddings import EMBEDDING_DIMENSION, Embedder
from app.models import Chunk
from app.repositories import documents
from app.services.chunking import ChunkDraft, chunk_document
from app.services.document_parsing import InvalidDocumentError, extract_text

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

RETRYING_MESSAGE = "Processing hit a temporary problem. Retrying automatically."
GAVE_UP_MESSAGE = "Processing failed after several attempts. Use Retry to try again."


class PermanentIngestionError(Exception):
    """Retrying won't help. The message is safe to show admins."""


@dataclass(frozen=True)
class IngestionResult:
    outcome: Literal["ready", "skipped", "missing"]
    chunk_count: int = 0


def _without_repeats(drafts: list[ChunkDraft]) -> list[ChunkDraft]:
    """Keeps the first copy of each identical passage (repeated footers, boilerplate).

    Repeats add nothing to search, and thousands of identical vectors crowd out real
    matches."""
    seen: set[str] = set()
    unique = []
    for draft in drafts:
        if draft.content not in seen:
            seen.add(draft.content)
            unique.append(draft)
    return unique


async def ingest_document(
    session_factory: SessionFactory,
    storage: Storage,
    embedder: Embedder,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
) -> IngestionResult:
    log = {"tenant_id": str(tenant_id), "document_id": str(document_id)}

    async with session_factory() as session:
        document = await documents.get(session, tenant_id, document_id, for_update=True)
        if document is None:
            return IngestionResult("missing")
        if document.status not in (DocumentStatus.QUEUED, DocumentStatus.PROCESSING):
            # Already finished: a duplicate delivery of the task, or a reprocess raced it.
            await session.commit()  # nothing changed; releases the row lock
            return IngestionResult("skipped")
        document.status = DocumentStatus.PROCESSING.value
        document.attempts += 1
        document.error = None
        kind = DocumentKind(document.kind)
        storage_key = document.storage_key
        content_hash = document.content_hash
        await session.commit()

    logger.info("document processing started", extra=log)
    try:
        data = await anyio.to_thread.run_sync(storage.read, storage_key)
    except FileNotFoundError as exc:
        raise PermanentIngestionError("The uploaded file is missing. Upload it again.") from exc
    if hashlib.sha256(data).hexdigest() != content_hash:
        raise PermanentIngestionError("The stored file doesn't match the upload. Upload it again.")

    try:
        pages = extract_text(kind, data)
    except InvalidDocumentError as exc:
        raise PermanentIngestionError(str(exc)) from exc
    drafts = _without_repeats(
        chunk_document(
            kind, pages, count_tokens=embedder.count_tokens, max_tokens=embedder.max_tokens
        )
    )
    if not drafts:
        raise PermanentIngestionError("No text found in this document.")
    vectors = embedder.embed([draft.content for draft in drafts])
    if len(vectors) != len(drafts) or any(len(v) != EMBEDDING_DIMENSION for v in vectors):
        raise RuntimeError("Embedder returned vectors of the wrong shape")

    async with session_factory() as session:
        document = await documents.get(session, tenant_id, document_id, for_update=True)
        if document is None:
            logger.info("document deleted during processing", extra=log)
            return IngestionResult("missing")
        if document.status != DocumentStatus.PROCESSING:
            await session.commit()  # nothing changed; releases the row lock
            return IngestionResult("skipped")
        await documents.delete_chunks(session, tenant_id, document_id)
        session.add_all(
            Chunk(
                tenant_id=tenant_id,
                document_id=document_id,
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
        document.processed_at = datetime.now(UTC)
        await session.commit()

    logger.info("document ready", extra={**log, "chunks": len(drafts)})
    return IngestionResult("ready", chunk_count=len(drafts))


async def mark_status(
    session_factory: SessionFactory,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    status: DocumentStatus,
    error: str,
) -> None:
    """Records a failure or a pending retry. Leaves documents that already finished alone."""
    async with session_factory() as session:
        document = await documents.get(session, tenant_id, document_id, for_update=True)
        if document is None or document.status == DocumentStatus.READY:
            await session.commit()  # nothing changed; releases the row lock
            return
        document.status = status.value
        document.error = error
        await session.commit()
