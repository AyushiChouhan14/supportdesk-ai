import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Select, and_, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chunk, Document

_SIMPLE = literal_column("'simple'::regconfig")


@dataclass(frozen=True)
class ChunkHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    heading: str | None
    page: int | None
    content: str
    # Cosine similarity for vector hits, ts_rank_cd for text hits.
    score: float


def _base(tenant_id: uuid.UUID, score) -> Select:
    return (
        select(
            Chunk.id,
            Chunk.document_id,
            Document.title,
            Chunk.heading,
            Chunk.page,
            Chunk.content,
            score.label("score"),
        )
        .join(
            Document,
            and_(Document.tenant_id == Chunk.tenant_id, Document.id == Chunk.document_id),
        )
        .where(Chunk.tenant_id == tenant_id, Document.tenant_id == tenant_id)
    )


def _hits(rows) -> list[ChunkHit]:
    return [
        ChunkHit(
            chunk_id=row.id,
            document_id=row.document_id,
            title=row.title,
            heading=row.heading,
            page=row.page,
            content=row.content,
            score=float(row.score),
        )
        for row in rows
    ]


async def vector_search(
    session: AsyncSession, tenant_id: uuid.UUID, embedding: Sequence[float], limit: int
) -> list[ChunkHit]:
    """Exact cosine search over one tenant's chunks (no ANN index; see the Chunk model)."""
    distance = Chunk.embedding.cosine_distance(list(embedding))
    stmt = _base(tenant_id, 1 - distance).order_by(distance, Chunk.id).limit(limit)
    return _hits(await session.execute(stmt))


async def text_search(
    session: AsyncSession, tenant_id: uuid.UUID, query: str, limit: int
) -> list[ChunkHit]:
    """Full-text search with the 'simple' configuration.

    ``query`` is passed to websearch_to_tsquery, which never raises on odd input.
    """
    tsquery = func.websearch_to_tsquery(_SIMPLE, query)
    rank = func.ts_rank_cd(Chunk.search_vector, tsquery)
    stmt = (
        _base(tenant_id, rank)
        .where(Chunk.search_vector.op("@@")(tsquery))
        .order_by(rank.desc(), Chunk.id)
        .limit(limit)
    )
    return _hits(await session.execute(stmt))
