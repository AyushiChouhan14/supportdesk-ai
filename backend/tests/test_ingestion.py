import asyncio
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from tests.documents_helpers import (
    make_document,
    make_pdf,
    session_factory_for,
    upload_storage,
)
from tests.helpers import make_tenant

from app.core.documents import DocumentKind, DocumentStatus
from app.llm.embeddings import EMBEDDING_DIMENSION, EMBEDDING_MAX_TOKENS, FakeEmbedder
from app.models import Chunk, Document
from app.services.ingestion import (
    GAVE_UP_MESSAGE,
    PermanentIngestionError,
    ingest_document,
)
from app.workers import tasks
from app.workers.tasks import (
    MAX_ATTEMPTS,
    RETRY_BACKOFF_MAX_SECONDS,
    ingest_document_task,
    retry_delay,
)


async def run_ingest(session: AsyncSession, document: Document, embedder=None):
    return await ingest_document(
        session_factory_for(session),
        upload_storage(),
        embedder or FakeEmbedder(),
        document.tenant_id,
        document.id,
    )


async def chunks_of(session: AsyncSession, document: Document) -> list[Chunk]:
    result = await session.scalars(
        select(Chunk)
        .where(Chunk.tenant_id == document.tenant_id, Chunk.document_id == document.id)
        .order_by(Chunk.position)
    )
    return list(result.all())


async def test_ingestion_stores_embedded_chunks_and_marks_ready(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)

    result = await run_ingest(db_session, document)

    assert result.outcome == "ready"
    await db_session.refresh(document)
    assert document.status == "ready"
    assert document.attempts == 1
    assert document.error is None
    assert document.processed_at is not None
    chunks = await chunks_of(db_session, document)
    assert document.chunk_count == len(chunks) == result.chunk_count == 3
    assert [c.position for c in chunks] == [0, 1, 2]
    assert [c.heading for c in chunks] == [
        "Return policy",
        "Return policy > Return window",
        "Return policy > Innerwear",
    ]
    assert "Innerwear is not returnable." in chunks[2].content
    for chunk in chunks:
        assert chunk.tenant_id == tenant.id
        assert len(chunk.embedding) == EMBEDDING_DIMENSION
        assert 0 < chunk.token_count <= EMBEDDING_MAX_TOKENS


async def test_identical_passages_are_stored_once(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    data = b"# Terms\n\n" + b"Line of policy text. " * 5000 + b"\n\n# End\n\nFinal clause."
    document = await make_document(db_session, tenant, data, kind=DocumentKind.MARKDOWN)
    embedder = FakeEmbedder()

    result = await run_ingest(db_session, document, embedder)

    chunks = await chunks_of(db_session, document)
    contents = [c.content for c in chunks]
    assert len(contents) == len(set(contents)) == result.chunk_count
    assert result.chunk_count <= 4
    assert [c.position for c in chunks] == list(range(len(chunks)))
    assert contents[-1] == "End\nFinal clause."
    assert len(embedder.calls[0]) == result.chunk_count


async def test_pdf_chunks_record_their_page(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    data = make_pdf(["RETURNS\n\nWithin 14 days.", "SIZES\n\nSee the chart."])
    document = await make_document(db_session, tenant, data, kind=DocumentKind.PDF)

    await run_ingest(db_session, document)

    chunks = await chunks_of(db_session, document)
    assert [(c.heading, c.page) for c in chunks] == [("RETURNS", 1), ("SIZES", 2)]


async def test_reprocessing_replaces_chunks_instead_of_duplicating(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)
    await run_ingest(db_session, document)
    first_ids = {c.id for c in await chunks_of(db_session, document)}

    for _ in range(2):
        document.status = DocumentStatus.QUEUED.value
        await db_session.flush()
        await run_ingest(db_session, document)

    chunks = await chunks_of(db_session, document)
    assert len(chunks) == 3
    assert [c.position for c in chunks] == [0, 1, 2]
    assert first_ids.isdisjoint(c.id for c in chunks)
    await db_session.refresh(document)
    assert document.chunk_count == 3


async def test_a_duplicate_task_for_a_finished_document_does_nothing(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)
    await run_ingest(db_session, document)
    embedder = FakeEmbedder()

    result = await run_ingest(db_session, document, embedder)

    assert result.outcome == "skipped"
    assert embedder.calls == []
    assert len(await chunks_of(db_session, document)) == 3


async def test_missing_or_deleted_documents_are_ignored(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    result = await ingest_document(
        session_factory_for(db_session), upload_storage(), FakeEmbedder(), tenant.id, uuid.uuid4()
    )
    assert result.outcome == "missing"


async def test_a_document_deleted_mid_processing_leaves_no_chunks(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)
    factory = session_factory_for(db_session)
    opened = 0

    @asynccontextmanager
    async def delete_before_second_transaction():
        # The admin deletes the document while the worker is parsing and embedding.
        nonlocal opened
        opened += 1
        if opened == 2:
            await db_session.delete(document)
            await db_session.flush()
        async with factory() as session:
            yield session

    embedder = FakeEmbedder()
    result = await ingest_document(
        delete_before_second_transaction, upload_storage(), embedder, tenant.id, document.id
    )

    assert result.outcome == "missing"
    assert len(embedder.calls) == 1
    assert await db_session.scalar(select(func.count()).select_from(Chunk)) == 0


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ("missing_file", "missing"),
        ("tampered_file", "doesn't match"),
        ("blank_pdf", "No text found"),
    ],
)
async def test_permanent_problems_raise_a_safe_message(db_session, setup, message) -> None:
    tenant = await make_tenant(db_session, "acme")
    if setup == "missing_file":
        document = await make_document(db_session, tenant, store_file=False)
    elif setup == "tampered_file":
        document = await make_document(db_session, tenant)
        upload_storage().save(document.storage_key, b"# Changed on disk")
    else:
        document = await make_document(db_session, tenant, make_pdf([""]), kind=DocumentKind.PDF)

    with pytest.raises(PermanentIngestionError, match=message):
        await run_ingest(db_session, document)
    assert await chunks_of(db_session, document) == []


async def test_database_rejects_a_chunk_pointing_at_another_tenants_document(db_session) -> None:
    acme = await make_tenant(db_session, "acme")
    globex = await make_tenant(db_session, "globex")
    theirs = await make_document(db_session, globex)

    db_session.add(
        Chunk(
            tenant_id=acme.id,
            document_id=theirs.id,
            position=0,
            token_count=3,
            content="leak",
            embedding=FakeEmbedder().embed(["leak"])[0],
        )
    )
    with pytest.raises(IntegrityError, match="fk_chunks_tenant_document"):
        await db_session.flush()
    await db_session.rollback()


async def test_database_rejects_duplicate_chunk_positions(db_session) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)
    vector = FakeEmbedder().embed(["x"])[0]
    for _ in range(2):
        db_session.add(
            Chunk(
                tenant_id=tenant.id,
                document_id=document.id,
                position=0,
                token_count=3,
                content="x",
                embedding=vector,
            )
        )
    with pytest.raises(IntegrityError, match="uq_chunks_document_position"):
        await db_session.flush()
    await db_session.rollback()


# The Celery task runs synchronously (eager apply), in a worker thread so that its database
# calls can be sent back to the test's event loop and run inside the test transaction.


@pytest.fixture()
async def task_runs_in_test_transaction(db_session, monkeypatch):
    loop = asyncio.get_running_loop()
    factory = session_factory_for(db_session)

    def run_with_sessions(work):
        return asyncio.run_coroutine_threadsafe(work(factory), loop).result()

    monkeypatch.setattr(tasks, "run_with_sessions", run_with_sessions)


def use_embedder(monkeypatch, embedder) -> None:
    monkeypatch.setattr(tasks, "get_embedder", lambda settings: embedder)


async def apply_task(document: Document):
    return await asyncio.to_thread(
        ingest_document_task.apply, args=(str(document.tenant_id), str(document.id))
    )


class FlakyEmbedder(FakeEmbedder):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures
        self.attempts = 0

    def embed(self, texts):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise ConnectionError("temporary")
        return super().embed(texts)


async def test_task_processes_a_document(
    db_session, monkeypatch, task_runs_in_test_transaction
) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)
    use_embedder(monkeypatch, FakeEmbedder())

    result = await apply_task(document)

    assert result.successful()
    assert result.result == {"status": "ready", "chunks": 3}
    await db_session.refresh(document)
    assert document.status == "ready"


async def test_task_retries_temporary_errors_then_succeeds(
    db_session, monkeypatch, task_runs_in_test_transaction
) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)
    embedder = FlakyEmbedder(failures=2)
    use_embedder(monkeypatch, embedder)

    result = await apply_task(document)

    assert result.successful()
    assert embedder.attempts == 3
    await db_session.refresh(document)
    assert document.status == "ready"
    assert document.attempts == 3
    assert document.error is None
    assert len(await chunks_of(db_session, document)) == 3


async def test_task_gives_up_after_max_attempts(
    db_session, monkeypatch, task_runs_in_test_transaction
) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant)
    embedder = FlakyEmbedder(failures=100)
    use_embedder(monkeypatch, embedder)

    result = await apply_task(document)

    assert result.failed()
    assert embedder.attempts == MAX_ATTEMPTS
    await db_session.refresh(document)
    assert document.status == "failed"
    assert document.error == GAVE_UP_MESSAGE
    assert document.attempts == MAX_ATTEMPTS
    assert await chunks_of(db_session, document) == []


async def test_task_does_not_retry_permanent_failures(
    db_session, monkeypatch, task_runs_in_test_transaction
) -> None:
    tenant = await make_tenant(db_session, "acme")
    document = await make_document(db_session, tenant, make_pdf([""]), kind=DocumentKind.PDF)
    embedder = FakeEmbedder()
    use_embedder(monkeypatch, embedder)

    result = await apply_task(document)

    assert result.successful()
    assert result.result == {"status": "failed"}
    assert embedder.calls == []
    await db_session.refresh(document)
    assert document.status == "failed"
    assert document.attempts == 1
    assert "Scanned PDFs" in document.error


def test_task_is_configured_for_safe_redelivery_and_backoff() -> None:
    from app.workers.celery_app import DOCUMENTS_QUEUE, celery_app

    route = celery_app.amqp.router.route({}, ingest_document_task.name, args=("t", "d"))
    assert route["queue"].name == DOCUMENTS_QUEUE
    assert ingest_document_task.acks_late is True
    assert ingest_document_task.reject_on_worker_lost is True
    assert ingest_document_task.max_retries == MAX_ATTEMPTS - 1
    for retries in range(10):
        delay = retry_delay(retries)
        assert 0 <= delay <= min(RETRY_BACKOFF_MAX_SECONDS, 10 * 2**retries)
