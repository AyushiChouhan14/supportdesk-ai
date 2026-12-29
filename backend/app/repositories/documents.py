import uuid
from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chunk, Document


async def list_for_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> Sequence[Document]:
    result = await session.scalars(
        select(Document)
        .where(Document.tenant_id == tenant_id)
        .order_by(Document.created_at.desc(), Document.id)
    )
    return result.all()


async def count_for_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> int:
    value = await session.scalar(
        select(func.count()).select_from(Document).where(Document.tenant_id == tenant_id)
    )
    return int(value or 0)


async def get(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Document | None:
    query = select(Document).where(Document.tenant_id == tenant_id, Document.id == document_id)
    if for_update:
        query = query.with_for_update()
    return await session.scalar(query)


async def get_by_hash(
    session: AsyncSession, tenant_id: uuid.UUID, content_hash: str
) -> Document | None:
    return await session.scalar(
        select(Document).where(
            Document.tenant_id == tenant_id, Document.content_hash == content_hash
        )
    )


async def delete_chunks(
    session: AsyncSession, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> None:
    await session.execute(
        delete(Chunk).where(Chunk.tenant_id == tenant_id, Chunk.document_id == document_id)
    )


async def count_chunks(session: AsyncSession, tenant_id: uuid.UUID, document_id: uuid.UUID) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(Chunk)
        .where(Chunk.tenant_id == tenant_id, Chunk.document_id == document_id)
    )
    return count or 0
