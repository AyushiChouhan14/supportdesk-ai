import hashlib
import io
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pypdf import PdfReader, PdfWriter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.documents import STORED_EXTENSION, DocumentKind, DocumentStatus
from app.core.storage import LocalFileStorage, get_storage
from app.models import Document, Tenant
from app.services.ingestion import SessionFactory

POLICY_MD = b"""# Return policy

This policy applies to every order.

## Return window

You can return an item within 14 days of delivery. The window starts on the delivery date.

## Innerwear

Innerwear is not returnable. Innerwear can't be exchanged either.
"""


def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one line of Helvetica text per input line."""
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (
            f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(len(pages)))}]"
            f" /Count {len(pages)} >>"
        ).encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for index, text in enumerate(pages):
        ops = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
        for line in text.split("\n"):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({escaped}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * index} 0 R >>"
            ).encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def encrypted_pdf() -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf(["Secret terms"]))))
    writer.encrypt(user_password="secret", algorithm="RC4-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def upload_storage() -> LocalFileStorage:
    return get_storage(get_settings())


async def make_document(
    session: AsyncSession,
    tenant: Tenant,
    data: bytes = POLICY_MD,
    *,
    kind: DocumentKind = DocumentKind.MARKDOWN,
    status: DocumentStatus = DocumentStatus.QUEUED,
    title: str = "Return policy",
    store_file: bool = True,
) -> Document:
    document_id = uuid.uuid4()
    key = LocalFileStorage.key_for(tenant.id, document_id, STORED_EXTENSION[kind])
    if store_file:
        upload_storage().save(key, data)
    document = Document(
        id=document_id,
        tenant_id=tenant.id,
        title=title,
        filename=f"{title.lower().replace(' ', '-')}.{STORED_EXTENSION[kind]}",
        kind=kind.value,
        size_bytes=len(data),
        content_hash=hashlib.sha256(data).hexdigest(),
        storage_key=key,
        status=status.value,
    )
    session.add(document)
    await session.flush()
    return document


def session_factory_for(session: AsyncSession) -> SessionFactory:
    """Lets services that open their own sessions run inside the test transaction."""

    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise

    return scope
