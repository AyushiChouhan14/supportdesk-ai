import math
import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from tests.chat_helpers import KEYWORDS, POLICY_SECTIONS, KeywordEmbedder, make_ready_document
from tests.helpers import make_tenant

from app.core.chat import Evidence
from app.llm.embeddings import EMBEDDING_DIMENSION
from app.repositories import chunks as chunk_repo
from app.repositories.chunks import ChunkHit
from app.services import retrieval
from app.services.retrieval import (
    FALLBACK_MIN_SIMILARITY,
    MIN_SIMILARITY,
    RRF_K,
    assess_evidence,
    build_text_query,
    english_rendering,
    fuse,
    query_texts,
    shared_key_terms,
)


def test_text_query_keeps_meaningful_words_only() -> None:
    assert build_text_query("Can I return my innerwear?") == "return or innerwear"
    # "kab tak" (until when) is in the Hinglish glossary, so its English joins the query.
    assert build_text_query("refund kab tak milega?") == "refund or milega or long"
    assert build_text_query("रिफंड कितने दिन में मिलेगा?") == "रिफंड or दिन or मिलेगा"
    assert build_text_query("is it the?") is None


def test_hinglish_glossary_renders_romanized_hindi_in_english() -> None:
    assert english_rendering("paise wapas kab aayenge?") == "refund when arrive"
    assert english_rendering("kya main saamaan wapas kar sakta hoon?") == "item return main"
    # No glossary word: nothing to add.
    assert english_rendering("laptop bechte ho kya?") is None
    assert english_rendering("Can I return innerwear?") is None
    assert build_text_query("paise wapas kab aayenge?") == (
        "paise or wapas or aayenge or refund or arrive"
    )


def test_text_query_cannot_carry_search_operators() -> None:
    query = build_text_query("\"refund\" -innerwear OR return & (size) | x:* 'quoted'")
    assert query == "refund or innerwear or return or size or quoted"
    for operator in ('"', "-", "&", "|", "(", ")", ":", "*", "'"):
        assert operator not in query


def test_query_texts_add_key_terms_for_hinglish() -> None:
    assert query_texts("return kitne din me kar sakte hai?") == [
        "return kitne din me kar sakte hai?",
        "return din",
        "how many days return",
    ]
    assert query_texts("return window") == ["return window"]


def _hit(name: str, score: float) -> ChunkHit:
    return ChunkHit(
        chunk_id=uuid.uuid5(uuid.NAMESPACE_URL, name),
        document_id=uuid.uuid4(),
        title="Policy",
        heading=name,
        page=None,
        content=name,
        score=score,
    )


def test_reciprocal_rank_fusion_rewards_agreement() -> None:
    a, b, c = _hit("a", 0.9), _hit("b", 0.8), _hit("c", 0.7)
    # "a" is the best vector hit, but "b" and "c" are found by both searches.
    fused = fuse([[a, b, c]], [_hit("b", 3.0), _hit("c", 2.0)])
    assert [chunk.heading for chunk in fused] == ["b", "c", "a"]
    b_fused = fused[0]
    assert b_fused.vector_rank == 2 and b_fused.text_rank == 1
    assert b_fused.score == 1 / (RRF_K + 2) + 1 / (RRF_K + 1)
    assert b_fused.similarity == 0.8
    assert fused[2].text_rank is None and fused[2].score == 1 / (RRF_K + 1)


def test_fusion_keeps_the_best_similarity_across_query_vectors() -> None:
    fused = fuse([[_hit("a", 0.4)], [_hit("a", 0.6)]], [])
    assert fused[0].similarity == 0.6 and fused[0].vector_rank == 1


def test_evidence_threshold() -> None:
    assert assess_evidence(None) is Evidence.WEAK
    assert assess_evidence(MIN_SIMILARITY - 0.001) is Evidence.WEAK
    assert assess_evidence(MIN_SIMILARITY) is Evidence.STRONG
    # The fallback band does not open the gate without a text hit and two shared terms.
    assert assess_evidence(FALLBACK_MIN_SIMILARITY) is Evidence.WEAK
    assert assess_evidence(FALLBACK_MIN_SIMILARITY - 0.001) is Evidence.WEAK


def _chunk(content: str, score: float = 0.35) -> ChunkHit:
    return ChunkHit(
        chunk_id=uuid.uuid5(uuid.NAMESPACE_URL, content),
        document_id=uuid.uuid4(),
        title="Policy",
        heading="Condition",
        page=None,
        content=content,
        score=score,
    )


def test_keyword_fallback_only_in_the_band_with_two_shared_terms() -> None:
    question = "return parcels with tags attached please?"
    chunk = _chunk("Return and exchange policy\nItems need the original tags attached.")
    text_ids = {chunk.chunk_id}
    assert set(shared_key_terms(question, chunk.content)) >= {"return", "tags"}
    assert (
        assess_evidence(0.35, question=question, best_chunk=chunk, text_hit_ids=text_ids)
        is Evidence.STRONG
    )
    # One shared term is not enough.
    one = _chunk("Return and exchange policy\nYou can return an item within 14 days.")
    assert (
        assess_evidence(0.35, question=question, best_chunk=one, text_hit_ids={one.chunk_id})
        is Evidence.WEAK
    )
    # Below the fallback floor, even two shared terms stay weak.
    assert (
        assess_evidence(
            FALLBACK_MIN_SIMILARITY - 0.001,
            question=question,
            best_chunk=chunk,
            text_hit_ids=text_ids,
        )
        is Evidence.WEAK
    )
    # Two shared terms without a full-text hit stay weak.
    assert (
        assess_evidence(0.35, question=question, best_chunk=chunk, text_hit_ids=set())
        is Evidence.WEAK
    )


async def test_retrieval_finds_the_matching_section(db_session: AsyncSession) -> None:
    tenant = await make_tenant(db_session, "retrieval-a")
    await make_ready_document(db_session, tenant, POLICY_SECTIONS)
    found = await retrieval.retrieve(
        db_session, KeywordEmbedder(), tenant.id, "Can I return innerwear?"
    )
    assert found.evidence is Evidence.STRONG
    assert found.chunks[0].heading == "Return policy > Innerwear"
    assert found.chunks[0].vector_rank == 1 and found.chunks[0].text_rank is not None
    assert found.text_matches >= 1


class ScriptedEmbedder:
    """Returns fixed vectors in order, one per query text."""

    def __init__(self, vectors: list[list[float]]) -> None:
        self.vectors = vectors

    def embed(self, texts: list[str]) -> list[list[float]]:
        assert len(texts) == len(self.vectors)
        return self.vectors


def _unit(weights: dict[int, float]) -> list[float]:
    values = [0.0] * EMBEDDING_DIMENSION
    for axis, weight in weights.items():
        values[axis] = weight
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


async def test_query_variants_that_find_nothing_do_not_rank(db_session: AsyncSession) -> None:
    tenant = await make_tenant(db_session, "retrieval-variants")
    await make_ready_document(db_session, tenant, POLICY_SECTIONS)
    question = "paise kab milenge?"
    assert len(query_texts(question)) == 3  # message, key terms, English rendering
    # The message and its key terms lean (below the evidence bar) towards Innerwear and
    # away from Refunds, like romanized Hindi does with the real model. The English
    # rendering points at Refunds. Two noisy lists would outvote it in the fusion.
    axis = {keyword: index for index, keyword in enumerate(KEYWORDS, start=1)}
    noise = _unit({0: 1.0, axis["innerwear"]: 0.3, axis["return"]: 0.1, axis["refund"]: -0.1})
    rendering = KeywordEmbedder.vector("refund")
    found = await retrieval.retrieve(
        db_session, ScriptedEmbedder([noise, noise, rendering]), tenant.id, question
    )
    assert found.evidence is Evidence.STRONG
    assert found.text_matches == 0
    assert found.chunks[0].heading == "Return policy > Refunds"

    # When every variant is below the bar, all lists still rank (evidence stays weak).
    found = await retrieval.retrieve(
        db_session, ScriptedEmbedder([noise, noise, noise]), tenant.id, question
    )
    assert found.evidence is Evidence.WEAK
    assert found.chunks[0].heading == "Return policy > Innerwear"


async def test_unrelated_question_is_weak_evidence(db_session: AsyncSession) -> None:
    tenant = await make_tenant(db_session, "retrieval-b")
    await make_ready_document(db_session, tenant, POLICY_SECTIONS)
    found = await retrieval.retrieve(
        db_session, KeywordEmbedder(), tenant.id, "Do you sell laptops?"
    )
    assert found.evidence is Evidence.WEAK
    assert found.best_similarity is not None and found.best_similarity < MIN_SIMILARITY
    assert found.text_matches == 0


async def test_retrieval_never_returns_another_tenants_chunks(db_session: AsyncSession) -> None:
    mine = await make_tenant(db_session, "retrieval-mine")
    other = await make_tenant(db_session, "retrieval-other")
    # The other tenant has an exact match for the question; this tenant has nothing.
    await make_ready_document(
        db_session, other, [("Innerwear", "Can I return innerwear? Yes, innerwear returns.")]
    )
    embedder = KeywordEmbedder()
    question = "Can I return innerwear?"
    found = await retrieval.retrieve(db_session, embedder, mine.id, question)
    assert found.chunks == [] and found.best_similarity is None
    assert found.evidence is Evidence.WEAK

    vector = embedder.vector(question)
    assert await chunk_repo.vector_search(db_session, mine.id, vector, 10) == []
    assert await chunk_repo.text_search(db_session, mine.id, "innerwear", 10) == []
    assert len(await chunk_repo.vector_search(db_session, other.id, vector, 10)) == 1


async def test_full_text_search_handles_devanagari(db_session: AsyncSession) -> None:
    tenant = await make_tenant(db_session, "retrieval-hindi")
    await make_ready_document(
        db_session,
        tenant,
        [("रिफंड", "रिफंड 5 से 7 दिनों में मिलता है।"), ("Shipping", "Shipping is free.")],
        title="नीति",
    )
    hits = await chunk_repo.text_search(
        db_session, tenant.id, build_text_query("रिफंड कब मिलेगा?") or "", 10
    )
    assert [hit.heading for hit in hits] == ["नीति > रिफंड"]


async def test_odd_search_input_never_errors(db_session: AsyncSession) -> None:
    tenant = await make_tenant(db_session, "retrieval-odd")
    await make_ready_document(db_session, tenant, POLICY_SECTIONS)
    for raw in ["'); DROP TABLE chunks; --", "!!!", "a & | ! <-> b", "\x00"]:
        query = build_text_query(raw)
        if query:
            await chunk_repo.text_search(db_session, tenant.id, query, 5)
    # websearch_to_tsquery accepts anything, even input build_text_query would never send.
    await chunk_repo.text_search(db_session, tenant.id, "return & | ! (", 5)
