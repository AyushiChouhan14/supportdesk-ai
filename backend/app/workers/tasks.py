import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from celery import Task
from celery.utils.time import get_exponential_backoff_interval
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.documents import DocumentStatus
from app.core.storage import get_storage
from app.llm.embeddings import get_embedder
from app.services.ingestion import (
    GAVE_UP_MESSAGE,
    RETRYING_MESSAGE,
    PermanentIngestionError,
    SessionFactory,
    ingest_document,
    mark_status,
)
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

INGEST_TASK = "supportdesk.documents.ingest"
MAX_ATTEMPTS = 5
RETRY_BACKOFF_SECONDS = 10
RETRY_BACKOFF_MAX_SECONDS = 600


async def _with_sessions[T](work: Callable[[SessionFactory], Awaitable[T]]) -> T:
    # Each task runs in a fresh event loop, so it gets its own engine instead of sharing
    # the API's pooled one, whose connections belong to another loop.
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, autoflush=False, expire_on_commit=False)

    @asynccontextmanager
    async def session_scope() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    try:
        return await work(session_scope)
    finally:
        await engine.dispose()


def run_with_sessions[T](work: Callable[[SessionFactory], Awaitable[T]]) -> T:
    """Runs async database work from a sync Celery task. Tests replace this."""
    return asyncio.run(_with_sessions(work))


def retry_delay(retries: int) -> int:
    return get_exponential_backoff_interval(
        factor=RETRY_BACKOFF_SECONDS,
        retries=retries,
        maximum=RETRY_BACKOFF_MAX_SECONDS,
        full_jitter=True,
    )


def _mark(tenant_id: uuid.UUID, document_id: uuid.UUID, status: DocumentStatus, error: str) -> None:
    try:
        run_with_sessions(
            lambda sessions: mark_status(sessions, tenant_id, document_id, status, error)
        )
    except Exception:
        logger.exception(
            "could not record document status",
            extra={"document_id": str(document_id), "status": status.value},
        )


@celery_app.task(
    bind=True,
    name=INGEST_TASK,
    max_retries=MAX_ATTEMPTS - 1,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=600,
    time_limit=660,
)
def ingest_document_task(self: Task, tenant_id: str, document_id: str) -> dict[str, Any]:
    tenant = uuid.UUID(tenant_id)
    document = uuid.UUID(document_id)
    log = {"tenant_id": tenant_id, "document_id": document_id, "attempt": self.request.retries + 1}
    settings = get_settings()

    try:
        result = run_with_sessions(
            lambda sessions: ingest_document(
                sessions, get_storage(settings), get_embedder(settings), tenant, document
            )
        )
    except PermanentIngestionError as exc:
        logger.warning("document failed", extra={**log, "reason": str(exc)})
        _mark(tenant, document, DocumentStatus.FAILED, str(exc))
        return {"status": DocumentStatus.FAILED.value}
    except Exception as exc:
        logger.warning("document processing error", extra={**log, "error_type": type(exc).__name__})
        if self.request.retries >= self.max_retries:
            _mark(tenant, document, DocumentStatus.FAILED, GAVE_UP_MESSAGE)
            raise
        _mark(tenant, document, DocumentStatus.QUEUED, RETRYING_MESSAGE)
        raise self.retry(exc=exc, countdown=retry_delay(self.request.retries)) from exc

    return {"status": result.outcome, "chunks": result.chunk_count}


def enqueue_ingestion(tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
    ingest_document_task.delay(str(tenant_id), str(document_id))
