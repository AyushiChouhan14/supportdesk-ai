import uuid
from datetime import UTC, datetime, timedelta

import boto3
import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from tests.documents_helpers import (
    POLICY_MD,
    encrypted_pdf,
    make_document,
    make_pdf,
    session_factory_for,
    upload_storage,
)
from tests.helpers import access_token_for, bearer, make_tenant, make_user
from tests.s3_helpers import BUCKET, s3_endpoint, s3_settings, s3_storage_for  # noqa: F401

from app.api.deps import get_document_storage, get_ingestion_enqueuer
from app.core.documents import MAX_UPLOAD_BYTES, DocumentStatus
from app.core.roles import Role
from app.core.storage import S3Storage, get_storage
from app.llm.embeddings import FakeEmbedder
from app.main import app
from app.models import Chunk, Document, Tenant
from app.services.ingestion import ingest_document


async def tenant_with_staff(session: AsyncSession, slug: str) -> Tenant:
    tenant = await make_tenant(session, slug)
    await make_user(session, tenant, f"admin@{slug}.test", Role.ADMIN)
    await make_user(session, tenant, f"agent@{slug}.test", Role.AGENT)
    await make_user(session, tenant, f"customer@{slug}.test", Role.CUSTOMER)
    return tenant


async def headers(client: httpx.AsyncClient, slug: str, role: str = "admin") -> dict[str, str]:
    return bearer(await access_token_for(client, slug, f"{role}@{slug}.test"))


async def upload(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    filename: str = "return-policy.md",
    data: bytes = POLICY_MD,
    content_type: str = "text/markdown",
    **fields: str,
) -> httpx.Response:
    return await client.post(
        "/documents", headers=auth, files={"file": (filename, data, content_type)}, data=fields
    )


async def test_admin_uploads_markdown_and_it_is_queued(client, db_session, enqueued) -> None:
    tenant = await tenant_with_staff(db_session, "acme")
    auth = await headers(client, "acme")

    response = await upload(client, auth)

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert body["duplicate"] is False
    document = body["document"]
    assert document["status"] == "queued"
    assert document["kind"] == "markdown"
    assert document["title"] == "Return policy"
    assert document["filename"] == "return-policy.md"
    assert document["size_bytes"] == len(POLICY_MD)
    assert "storage_key" not in document and "content_hash" not in document

    row = await db_session.get(Document, uuid.UUID(document["id"]))
    assert row.tenant_id == tenant.id
    assert row.storage_key == f"{tenant.id}/{row.id}.md"
    assert upload_storage().read(row.storage_key) == POLICY_MD
    assert enqueued == [(tenant.id, row.id)]


async def test_admin_uploads_pdf_and_text(client, db_session, enqueued) -> None:
    await tenant_with_staff(db_session, "acme")
    auth = await headers(client, "acme")

    pdf = await upload(client, auth, "terms.pdf", make_pdf(["Terms"]), "application/pdf")
    text = await upload(client, auth, "faq.txt", b"Shipping is free.", "text/plain", title="FAQ")

    assert pdf.status_code == text.status_code == 201
    assert pdf.json()["document"]["kind"] == "pdf"
    assert text.json()["document"]["title"] == "FAQ"
    assert len(enqueued) == 2


async def test_same_content_is_not_stored_twice_per_tenant(client, db_session, enqueued) -> None:
    await tenant_with_staff(db_session, "acme")
    await tenant_with_staff(db_session, "globex")
    acme = await headers(client, "acme")

    first = await upload(client, acme)
    again = await upload(client, acme, "renamed.md", title="Another title")
    other_tenant = await upload(client, await headers(client, "globex"))

    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["document"]["id"] == first.json()["document"]["id"]
    assert other_tenant.status_code == 201
    assert other_tenant.json()["document"]["id"] != first.json()["document"]["id"]
    assert len(enqueued) == 2
    count = await db_session.scalar(select(func.count()).select_from(Document))
    assert count == 2


async def test_tenant_comes_from_the_token_not_the_form(client, db_session) -> None:
    acme = await tenant_with_staff(db_session, "acme")
    globex = await tenant_with_staff(db_session, "globex")

    response = await upload(client, await headers(client, "acme"), tenant_id=str(globex.id))

    assert response.status_code == 201
    row = await db_session.get(Document, uuid.UUID(response.json()["document"]["id"]))
    assert row.tenant_id == acme.id


@pytest.mark.parametrize("role", ["agent", "customer"])
async def test_only_admins_can_manage_documents(client, db_session, enqueued, role) -> None:
    tenant = await tenant_with_staff(db_session, "acme")
    document = await make_document(db_session, tenant)
    auth = await headers(client, "acme", role)

    responses = [
        await client.get("/documents", headers=auth),
        await upload(client, auth),
        await client.delete(f"/documents/{document.id}", headers=auth),
        await client.post(f"/documents/{document.id}/reprocess", headers=auth),
    ]

    assert [r.status_code for r in responses] == [403, 403, 403, 403]
    assert enqueued == []
    assert await db_session.get(Document, document.id) is not None


async def test_documents_require_authentication(client) -> None:
    some_id = uuid.uuid4()
    responses = [
        await client.get("/documents"),
        await client.post("/documents", files={"file": ("a.md", b"x", "text/markdown")}),
        await client.delete(f"/documents/{some_id}"),
        await client.post(f"/documents/{some_id}/reprocess"),
    ]
    assert [r.status_code for r in responses] == [401, 401, 401, 401]


async def test_admins_cannot_see_or_touch_another_tenants_documents(
    client, db_session, enqueued
) -> None:
    await tenant_with_staff(db_session, "acme")
    globex = await tenant_with_staff(db_session, "globex")
    theirs = await make_document(db_session, globex, status=DocumentStatus.READY)
    auth = await headers(client, "acme")

    listing = await client.get("/documents", headers=auth)
    deleted = await client.delete(f"/documents/{theirs.id}", headers=auth)
    reprocessed = await client.post(f"/documents/{theirs.id}/reprocess", headers=auth)

    assert listing.status_code == 200 and listing.json() == []
    assert deleted.status_code == 404
    assert reprocessed.status_code == 404
    assert enqueued == []
    await db_session.refresh(theirs)
    assert theirs.status == "ready"
    assert upload_storage().exists(theirs.storage_key)


async def test_list_shows_newest_first(client, db_session) -> None:
    tenant = await tenant_with_staff(db_session, "acme")
    older = await make_document(db_session, tenant, b"old", title="Old")
    newer = await make_document(db_session, tenant, b"new", title="New")
    await db_session.execute(
        update(Document)
        .where(Document.id == older.id)
        .values(created_at=datetime.now(UTC) - timedelta(days=1))
    )

    response = await client.get("/documents", headers=await headers(client, "acme"))

    assert [d["id"] for d in response.json()] == [str(newer.id), str(older.id)]


@pytest.mark.parametrize(
    ("filename", "data", "status", "message"),
    [
        ("malware.exe", b"MZ", 422, "PDF, Markdown"),
        ("policy.docx", b"PK\x03\x04", 422, "PDF, Markdown"),
        ("fake.pdf", b"plain text", 422, "isn't a PDF"),
        ("sneaky.md", make_pdf(["x"]), 422, "This is a PDF"),
        ("broken.pdf", b"%PDF-1.4 garbage", 422, "damaged"),
        ("locked.pdf", encrypted_pdf(), 422, "Password-protected"),
        ("blank.txt", b"", 422, "empty"),
        ("latin1.txt", "café".encode("latin-1"), 422, "UTF-8"),
        ("big.txt", b"a" * (MAX_UPLOAD_BYTES + 1), 413, "5 MB"),
    ],
)
async def test_invalid_uploads_are_rejected(
    client, db_session, enqueued, filename, data, status, message
) -> None:
    await tenant_with_staff(db_session, "acme")

    response = await upload(client, await headers(client, "acme"), filename, data)

    assert response.status_code == status, response.text
    assert message in response.json()["detail"]
    assert enqueued == []
    assert await db_session.scalar(select(func.count()).select_from(Document)) == 0


async def test_a_file_of_exactly_5_mb_is_accepted(client, db_session) -> None:
    await tenant_with_staff(db_session, "acme")
    response = await upload(
        client, await headers(client, "acme"), "big.txt", b"a" * MAX_UPLOAD_BYTES
    )
    assert response.status_code == 201, response.text


async def test_oversized_bodies_are_refused_before_parsing(client, db_session) -> None:
    await tenant_with_staff(db_session, "acme")
    auth = await headers(client, "acme")

    response = await client.post(
        "/documents",
        headers={**auth, "Content-Type": "multipart/form-data; boundary=x"},
        content=b"x" * (MAX_UPLOAD_BYTES + 100 * 1024),
    )

    assert response.status_code == 413


async def test_malformed_requests_are_rejected(client, db_session) -> None:
    await tenant_with_staff(db_session, "acme")
    auth = await headers(client, "acme")

    as_json = await client.post("/documents", headers=auth, json={"file": "x"})
    no_file = await client.post("/documents", headers=auth, data={"title": "x"}, files={})
    two_files = await client.post(
        "/documents",
        headers=auth,
        files=[
            ("file", ("a.md", b"a", "text/markdown")),
            ("file", ("b.md", b"b", "text/markdown")),
        ],
    )

    async def chunked():
        yield b"--x\r\n"

    no_length = await client.post(
        "/documents",
        headers={**auth, "Content-Type": "multipart/form-data; boundary=x"},
        content=chunked(),
    )

    assert as_json.status_code == 422
    assert no_file.status_code == 422
    assert two_files.status_code == 400
    assert no_length.status_code == 411


async def test_upload_is_marked_failed_when_the_queue_is_down(client, db_session) -> None:
    await tenant_with_staff(db_session, "acme")

    def broken(tenant_id, document_id):
        raise ConnectionError("broker unreachable")

    app.dependency_overrides[get_ingestion_enqueuer] = lambda: broken
    response = await upload(client, await headers(client, "acme"))

    assert response.status_code == 201
    document = response.json()["document"]
    assert document["status"] == "failed"
    assert "Retry" in document["error"]


async def test_with_s3_storage_a_worker_on_another_host_ingests_the_upload(
    client,
    db_session,
    enqueued,
    s3_endpoint,  # noqa: F811
) -> None:
    tenant = await tenant_with_staff(db_session, "acme")
    api_storage = s3_storage_for(s3_settings(s3_endpoint, s3_key_prefix="api-test/"))
    app.dependency_overrides[get_document_storage] = lambda: api_storage

    response = await upload(client, await headers(client, "acme"))
    assert response.status_code == 201, response.text
    document = await db_session.get(Document, uuid.UUID(response.json()["document"]["id"]))
    assert enqueued == [(tenant.id, document.id)]

    # A new process with no shared disk: its own S3 client, the same bucket and settings.
    worker_storage = S3Storage(
        boto3.client(
            "s3",
            endpoint_url=s3_endpoint,
            region_name="us-east-1",
            aws_access_key_id="test",
            aws_secret_access_key="test",
        ),
        BUCKET,
        "api-test/",
    )
    result = await ingest_document(
        session_factory_for(db_session), worker_storage, FakeEmbedder(), tenant.id, document.id
    )
    assert result.outcome == "ready" and result.chunk_count > 0

    deleted = await client.delete(
        f"/documents/{document.id}", headers=await headers(client, "acme")
    )
    assert deleted.status_code == 204
    assert not worker_storage.exists(document.storage_key)


async def test_an_upload_is_refused_with_503_when_storage_is_down(client, db_session) -> None:
    await tenant_with_staff(db_session, "acme")
    down = get_storage(s3_settings("http://127.0.0.1:9", s3_region="eu-west-2"))
    app.dependency_overrides[get_document_storage] = lambda: down

    response = await upload(client, await headers(client, "acme"))

    assert response.status_code == 503
    assert response.json()["detail"] == "Uploads are temporarily unavailable. Try again."
    assert await db_session.scalar(select(func.count()).select_from(Document)) == 0


async def test_delete_removes_row_chunks_and_file(client, db_session) -> None:
    tenant = await tenant_with_staff(db_session, "acme")
    document = await make_document(db_session, tenant, status=DocumentStatus.READY)
    vector = FakeEmbedder().embed(["x"])[0]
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
    await db_session.flush()

    response = await client.delete(
        f"/documents/{document.id}", headers=await headers(client, "acme")
    )

    assert response.status_code == 204
    assert await db_session.scalar(select(func.count()).select_from(Document)) == 0
    assert await db_session.scalar(select(func.count()).select_from(Chunk)) == 0
    assert not upload_storage().exists(document.storage_key)
    again = await client.delete(f"/documents/{document.id}", headers=await headers(client, "acme"))
    assert again.status_code == 404


@pytest.mark.parametrize("status", [DocumentStatus.READY, DocumentStatus.FAILED])
async def test_reprocess_requeues_finished_documents(client, db_session, enqueued, status) -> None:
    tenant = await tenant_with_staff(db_session, "acme")
    document = await make_document(db_session, tenant, status=status)
    document.error = "old error"
    document.attempts = 5
    await db_session.flush()

    response = await client.post(
        f"/documents/{document.id}/reprocess", headers=await headers(client, "acme")
    )

    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued"
    assert response.json()["error"] is None
    assert response.json()["attempts"] == 0
    assert enqueued == [(tenant.id, document.id)]


@pytest.mark.parametrize("status", [DocumentStatus.QUEUED, DocumentStatus.PROCESSING])
async def test_reprocess_conflicts_while_in_progress_unless_stale(
    client, db_session, enqueued, status
) -> None:
    tenant = await tenant_with_staff(db_session, "acme")
    document = await make_document(db_session, tenant, status=status)
    auth = await headers(client, "acme")

    busy = await client.post(f"/documents/{document.id}/reprocess", headers=auth)
    assert busy.status_code == 409
    assert enqueued == []

    await db_session.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
    )
    stale = await client.post(f"/documents/{document.id}/reprocess", headers=auth)
    assert stale.status_code == 202
    assert enqueued == [(tenant.id, document.id)]


async def test_unknown_document_ids_return_404(client, db_session) -> None:
    await tenant_with_staff(db_session, "acme")
    auth = await headers(client, "acme")
    missing = uuid.uuid4()
    assert (await client.delete(f"/documents/{missing}", headers=auth)).status_code == 404
    assert (await client.post(f"/documents/{missing}/reprocess", headers=auth)).status_code == 404
    assert (await client.delete("/documents/not-a-uuid", headers=auth)).status_code == 422
