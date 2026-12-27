"""Admin knowledge-base documents: upload, list, reprocess, delete."""

import hashlib
import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.documents import STORED_EXTENSION, DocumentStatus
from app.core.errors import ConflictError, NotFoundError, UnprocessableError
from app.core.storage import LocalFileStorage
from app.models import Document, User
from app.repositories import documents
from app.services.document_parsing import InvalidDocumentError, validate_upload

logger = logging.getLogger(__name__)

Enqueue = Callable[[uuid.UUID, uuid.UUID], None]

ENQUEUE_FAILED_MESSAGE = "Couldn't queue this document for processing. Use Retry."
# A document stuck in queued or processing this long (worker died, broker lost the task)
# can be retried by hand.
STALE_AFTER = timedelta(minutes=15)


async def list_documents(session: AsyncSession, admin: User) -> Sequence[Document]:
    return await documents.list_for_tenant(session, admin.tenant_id)


async def enqueue_or_mark_failed(
    session: AsyncSession, enqueue: Enqueue, document: Document
) -> None:
    """Hands a committed document to the worker. If the broker is down, marks it failed
    so an admin can retry, instead of leaving it queued forever."""
    try:
        enqueue(document.tenant_id, document.id)
    except Exception as exc:
        logger.warning(
            "could not enqueue document",
            extra={"document_id": str(document.id), "error_type": type(exc).__name__},
        )
        document.status = DocumentStatus.FAILED.value
        document.error = ENQUEUE_FAILED_MESSAGE
        await session.commit()


async def upload_document(
    session: AsyncSession,
    storage: LocalFileStorage,
    enqueue: Enqueue,
    admin: User,
    *,
    filename: str | None,
    data: bytes,
    title: str | None,
) -> tuple[Document, bool]:
    """Stores and queues a new document. Returns (document, duplicate)."""
    try:
        upload = validate_upload(filename, data, title)
    except InvalidDocumentError as exc:
        raise UnprocessableError(str(exc)) from exc

    content_hash = hashlib.sha256(data).hexdigest()
    existing = await documents.get_by_hash(session, admin.tenant_id, content_hash)
    if existing is not None:
        return existing, True

    document_id = uuid.uuid4()
    key = storage.key_for(admin.tenant_id, document_id, STORED_EXTENSION[upload.kind])
    storage.save(key, data)
    document = Document(
        id=document_id,
        tenant_id=admin.tenant_id,
        title=upload.title,
        filename=upload.filename,
        kind=upload.kind.value,
        size_bytes=len(data),
        content_hash=content_hash,
        storage_key=key,
        status=DocumentStatus.QUEUED.value,
    )
    session.add(document)
    try:
        await session.commit()
    except IntegrityError:
        # Someone uploaded the same content at the same moment.
        await session.rollback()
        storage.delete(key)
        existing = await documents.get_by_hash(session, admin.tenant_id, content_hash)
        if existing is None:
            raise
        return existing, True
    except BaseException:
        storage.delete(key)
        raise

    logger.info(
        "document uploaded",
        extra={"document_id": str(document.id), "kind": upload.kind.value, "bytes": len(data)},
    )
    # Only after commit, so the worker can never pick up a row that doesn't exist yet.
    await enqueue_or_mark_failed(session, enqueue, document)
    return document, False


def _is_stale(document: Document) -> bool:
    return document.updated_at < datetime.now(UTC) - STALE_AFTER


async def reprocess_document(
    session: AsyncSession, enqueue: Enqueue, admin: User, document_id: uuid.UUID
) -> Document:
    document = await documents.get(session, admin.tenant_id, document_id, for_update=True)
    if document is None:
        raise NotFoundError("Document not found")
    if document.status in (DocumentStatus.QUEUED, DocumentStatus.PROCESSING) and not _is_stale(
        document
    ):
        raise ConflictError("This document is already being processed")
    document.status = DocumentStatus.QUEUED.value
    document.error = None
    document.attempts = 0
    await session.commit()
    await enqueue_or_mark_failed(session, enqueue, document)
    return document


async def delete_document(
    session: AsyncSession, storage: LocalFileStorage, admin: User, document_id: uuid.UUID
) -> None:
    document = await documents.get(session, admin.tenant_id, document_id, for_update=True)
    if document is None:
        raise NotFoundError("Document not found")
    key = document.storage_key
    await session.delete(document)
    await session.commit()
    # The row (and its chunks, by cascade) is gone first; a leftover file is harmless.
    try:
        storage.delete(key)
    except OSError:
        logger.warning("could not delete document file", extra={"document_id": str(document_id)})
    logger.info("document deleted", extra={"document_id": str(document_id)})
