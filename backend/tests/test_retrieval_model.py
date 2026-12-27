"""Retrieval quality with the real embedding model on the seeded demo policies.

Opt-in (RUN_MODEL_TESTS=1) because it loads the model. Run it after changing the model,
the policies, the glossary or MIN_SIMILARITY.
"""

import os

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.documents_helpers import session_factory_for, upload_storage
from tests.retrieval_cases import (
    ANSWERABLE,
    KNOWN_MISSES,
    NEAR_MISSES,
    PURE_HINGLISH,
    UNANSWERABLE,
)
from tests.test_seed import seed_settings

from app.core.chat import Evidence
from app.core.config import get_settings
from app.db.seed import seed
from app.models import Document, Tenant
from app.repositories import chunks as chunk_repo
from app.services import retrieval
from app.services.ingestion import ingest_document

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_MODEL_TESTS") != "1",
    reason="loads the real embedding model; run with RUN_MODEL_TESTS=1",
)

HINDI = [(q, h) for q, h in ANSWERABLE if any("\u0900" <= ch <= "\u097f" for ch in q)]
# The pure Hinglish questions the glossary was tuned on (the rest are held out).
TUNED_PURE_HINGLISH = PURE_HINGLISH[:6]


@pytest.fixture(scope="module")
def embedder():
    from app.llm.embeddings import SentenceTransformerEmbedder

    return SentenceTransformerEmbedder(get_settings().embedding_model)


@pytest.fixture
async def drapeo(db_session: AsyncSession, embedder) -> Tenant:
    """Both demo tenants seeded with the same policies, Drapeo's ingested for real."""
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
    assert tenant is not None
    for document in await db_session.scalars(select(Document)):
        result = await ingest_document(
            session_factory_for(db_session),
            upload_storage(),
            embedder,
            document.tenant_id,
            document.id,
        )
        assert result.outcome == "ready", document.title
    return tenant


def _section_rank(found: retrieval.Retrieval, heading: str) -> int | None:
    for rank, chunk in enumerate(found.chunks, start=1):
        if (chunk.heading or "").endswith(heading):
            return rank
    return None


async def test_answerable_questions_find_their_section(db_session, embedder, drapeo) -> None:
    problems = []
    for question, heading in ANSWERABLE:
        found = await retrieval.retrieve(db_session, embedder, drapeo.id, question)
        rank = _section_rank(found, heading)
        if found.evidence is not Evidence.STRONG or rank is None:
            problems.append((question, round(found.best_similarity or 0, 3), rank))
    assert problems == []


async def test_unanswerable_questions_are_weak(db_session, embedder, drapeo) -> None:
    passed = []
    for question in UNANSWERABLE:
        found = await retrieval.retrieve(db_session, embedder, drapeo.id, question)
        if found.evidence is Evidence.STRONG:
            passed.append(question)
    assert sorted(passed) == sorted(NEAR_MISSES)


async def test_full_text_search_finds_nothing_for_hindi(db_session, embedder, drapeo) -> None:
    for question, heading in HINDI:
        query = retrieval.build_text_query(question)
        assert query is not None
        assert await chunk_repo.text_search(db_session, drapeo.id, query, 20) == []
        # The vector search carries it alone.
        found = await retrieval.retrieve(db_session, embedder, drapeo.id, question)
        assert found.text_matches == 0
        assert found.evidence is Evidence.STRONG and _section_rank(found, heading), question


async def test_pure_hinglish_needs_the_glossary(
    db_session, embedder, drapeo, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(retrieval, "HINGLISH_GLOSSARY", {})
        for question, heading in TUNED_PURE_HINGLISH:
            # Full-text search shares no words with the English policies...
            query = retrieval.build_text_query(question) or ""
            hits = await chunk_repo.text_search(db_session, drapeo.id, query, 20)
            assert not any((hit.heading or "").endswith(heading) for hit in hits), question
            # ...and the model, trained on Devanagari Hindi, can't place romanized Hindi.
            found = await retrieval.retrieve(db_session, embedder, drapeo.id, question)
            assert found.evidence is Evidence.WEAK, question

    for question, heading in TUNED_PURE_HINGLISH:
        found = await retrieval.retrieve(db_session, embedder, drapeo.id, question)
        assert found.evidence is Evidence.STRONG and _section_rank(found, heading), question


@pytest.mark.parametrize(("question", "heading"), KNOWN_MISSES)
@pytest.mark.xfail(reason="documented retrieval gap; see tests/retrieval_cases.py", strict=False)
async def test_known_misses(db_session, embedder, drapeo, question, heading) -> None:
    found = await retrieval.retrieve(db_session, embedder, drapeo.id, question)
    assert found.evidence is Evidence.STRONG and _section_rank(found, heading)


async def test_identical_policies_of_another_tenant_never_leak(
    db_session, embedder, drapeo
) -> None:
    own_documents = set(
        await db_session.scalars(select(Document.id).where(Document.tenant_id == drapeo.id))
    )
    other = await db_session.scalar(select(Tenant).where(Tenant.slug != "drapeo"))
    assert other is not None
    for question, _ in ANSWERABLE[:10]:
        found = await retrieval.retrieve(db_session, embedder, drapeo.id, question)
        assert found.chunks
        assert {chunk.document_id for chunk in found.chunks} <= own_documents
