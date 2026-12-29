"""Hybrid retrieval: vector similarity and full-text search, merged with reciprocal rank fusion.

Every query is filtered by the caller's tenant. Retrieved text is untrusted: it is only
ever shown to the LLM as quoted data and to the customer as plain text.
"""

import uuid
from dataclasses import dataclass, field

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.chat import Evidence
from app.llm.embeddings import Embedder
from app.repositories import chunks
from app.repositories.chunks import ChunkHit
from app.services.language import words

VECTOR_CANDIDATES = 20
TEXT_CANDIDATES = 20
# Chunks are at most 128 tokens, so 6 cost about 750 prompt tokens. On the labelled
# questions 5 was the smallest count that kept every answering section (3 lost two).
CONTEXT_CHUNKS = 6
RRF_K = 60
MAX_QUERY_TERMS = 16

# Evidence is strong when the best cosine similarity between the question (or its key
# terms) and a chunk reaches this. Measured with the real model on the seeded policies
# (tests/retrieval_cases.py): answerable questions scored 0.406 and up, off-topic ones
# 0.352 and below, so the cut sits between them. Near misses that share words with a
# policy ("cash on delivery": 0.47) pass this check; the LLM's NO_ANSWER reply catches
# those. Re-check with tests/test_retrieval_model.py after changing the model or policies.
MIN_SIMILARITY = 0.37
# Below the main cut, a near miss may still count as strong when the nearest chunk is also
# a full-text hit and shares at least two of the question's key terms. The floor keeps
# weaker off-topic questions from using that fallback.
FALLBACK_MIN_SIMILARITY = 0.33
FALLBACK_MIN_SHARED_TERMS = 2

# Words that carry no meaning on their own. 'simple' keeps every word, so without this a
# question would match any chunk containing "the" or "hai".
STOP_WORDS = frozenset(
    """
    a an the is are was were be been being am do does did done to of in on at by for from
    with about as into over after before up down out off than then so too very can could
    will would shall should may might must i me my mine we us our you your yours he she it
    its they them their this that these those what which who whom whose when where why how
    and or but if not no nor any all some there here have has had having get got just also
    please hi hello hey thanks thank pls plz ok okay
    hai hain hoon hun hu tha thi kya kyu kyun kyon kaise kaisa kaisi kab kitna kitne kitni
    kahan kaha kaun kon nahi nahin nhi na mera meri mere mujhe mujhko hum aap aapka aapki
    tum apna apni ka ki ke ko se mein mai aur ya bhi toh bhai yaar karna karni karo karu
    kar kiya kiye sakta sakti sakte hoga hogi raha rahi rahe chahiye ji batao bataiye
    dijiye wala wali wale agar lekin sirf kuch koi tak
    है हैं हूँ हूं था थी थे क्या क्यों कैसे कब कितना कितने कितनी कहाँ कहां कौन नहीं ना मेरा
    मेरी मेरे मुझे हम आप आपका आपकी तुम अपना अपनी का की के को से में और या भी तो करना
    कर सकता सकती सकते होगा होगी रहा रही रहे चाहिए जी बताइए बताओ दीजिए वाला वाली वाले अगर
    लेकिन सिर्फ कुछ कोई पर
    """.split()
)


# Romanized Hindi words common in support questions, with English search terms. The
# embedding model learned Hindi in Devanagari, not in Latin script, so a question like
# "paise wapas kab aayenge?" lands nowhere near the English refund policy (cosine ~0.24)
# and full-text search finds no shared words. Searching its English rendering as well
# fixes that for the words listed here; anything else still falls back to a person.
HINGLISH_GLOSSARY = {
    "wapas": "return", "wapis": "return", "vapas": "return", "lautana": "return",
    "lautao": "return", "paisa": "money", "paise": "money", "kitna": "how much",
    "saamaan": "item", "samaan": "item", "saman": "item", "kapda": "clothes",
    "kapde": "clothes", "din": "days", "hafte": "week", "naap": "size measure",
    "saiz": "size", "chota": "small size", "chhota": "small size", "bada": "large size",
    "tight": "size", "dheela": "size", "badalna": "exchange", "badalni": "exchange",
    "badal": "exchange", "badle": "exchange", "aayega": "delivery arrive",
    "aayegi": "delivery arrive", "aayenge": "arrive", "pahunchega": "delivery",
    "pahunchane": "delivery", "ghar": "home", "bhejo": "shipping",
    "bhejna": "shipping", "kharcha": "charges", "charge": "charges", "muft": "free",
    "radd": "cancel", "andar": "inner", "pehenne": "wear", "baniyan": "innerwear",
    "chaddi": "innerwear", "joote": "footwear", "chappal": "footwear",
    "lambai": "length", "kab": "when", "kitne": "how long",
    # Two-word phrases win over their words.
    "paise wapas": "refund", "paisa wapas": "refund", "paise vapas": "refund",
    "kab tak": "how long", "kitne din": "how many days", "ghar tak": "home delivery",
}  # fmt: skip


def english_rendering(message: str) -> str | None:
    """English search terms for the Hinglish words in the message, plus its other key
    terms, or None when no glossary word appears."""
    tokens = words(message)
    translated: list[str] = []
    used: set[str] = set()
    i = 0
    while i < len(tokens):
        phrase = " ".join(tokens[i : i + 2])
        if phrase in HINGLISH_GLOSSARY:
            translated.append(HINGLISH_GLOSSARY[phrase])
            used.update(tokens[i : i + 2])
            i += 2
            continue
        if tokens[i] in HINGLISH_GLOSSARY:
            translated.append(HINGLISH_GLOSSARY[tokens[i]])
            used.add(tokens[i])
        i += 1
    if not translated:
        return None
    others = [t for t in key_terms(message) if t not in used and t not in HINGLISH_GLOSSARY]
    return " ".join(dict.fromkeys(" ".join(translated + others).split()))


def key_terms(message: str) -> list[str]:
    """The message's meaningful words, lowercased and deduplicated, in order."""
    terms: list[str] = []
    for word in words(message):
        word = word.strip("_")
        if not word or word in STOP_WORDS or (len(word) < 2 and not word.isdigit()):
            continue
        if word not in terms:
            terms.append(word)
    return terms[:MAX_QUERY_TERMS]


def build_text_query(message: str) -> str | None:
    """Turns a message into an OR query of its meaningful words (and the English for any
    Hinglish glossary words), or None if it has none.

    Only word characters survive, so quotes and leading minus signs (websearch_to_tsquery
    operators) never reach the query. "or" is a stop word, so it can't act as an operator.
    """
    terms = key_terms(message)
    rendering = english_rendering(message)
    if rendering:
        terms += [t for t in key_terms(rendering) if t not in terms]
    return " or ".join(terms[:MAX_QUERY_TERMS]) or None


@dataclass
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    heading: str | None
    page: int | None
    content: str
    similarity: float | None = None
    vector_rank: int | None = None
    text_rank: int | None = None
    score: float = 0.0


@dataclass
class Retrieval:
    chunks: list[RetrievedChunk] = field(default_factory=list)
    best_similarity: float | None = None
    text_matches: int = 0
    evidence: Evidence = Evidence.WEAK


def _entry(found: dict[uuid.UUID, RetrievedChunk], hit: ChunkHit) -> RetrievedChunk:
    if hit.chunk_id not in found:
        found[hit.chunk_id] = RetrievedChunk(
            chunk_id=hit.chunk_id,
            document_id=hit.document_id,
            title=hit.title,
            heading=hit.heading,
            page=hit.page,
            content=hit.content,
        )
    return found[hit.chunk_id]


def fuse(vector_lists: list[list[ChunkHit]], text_hits: list[ChunkHit]) -> list[RetrievedChunk]:
    """Reciprocal rank fusion: score = sum of 1 / (RRF_K + rank) over every result list.

    Ranks, not raw scores, are combined, because cosine similarity and ts_rank_cd are on
    unrelated scales. A chunk's similarity is the best it got from any vector list.
    """
    found: dict[uuid.UUID, RetrievedChunk] = {}
    for hits in vector_lists:
        for rank, hit in enumerate(hits, start=1):
            entry = _entry(found, hit)
            entry.vector_rank = min(rank, entry.vector_rank or rank)
            entry.similarity = max(hit.score, entry.similarity or hit.score)
            entry.score += 1 / (RRF_K + rank)
    for rank, hit in enumerate(text_hits, start=1):
        entry = _entry(found, hit)
        entry.text_rank = rank
        entry.score += 1 / (RRF_K + rank)
    return sorted(
        found.values(),
        key=lambda c: (-c.score, -(c.similarity or 0.0), str(c.chunk_id)),
    )


def shared_key_terms(question: str, chunk_text: str) -> list[str]:
    """The question's key terms that appear as whole words in the chunk."""
    chunk_words = set(words(chunk_text))
    return [term for term in key_terms(question) if term in chunk_words]


def assess_evidence(
    best_similarity: float | None,
    *,
    question: str | None = None,
    best_chunk: ChunkHit | RetrievedChunk | None = None,
    text_hit_ids: set[uuid.UUID] | None = None,
) -> Evidence:
    if best_similarity is not None and best_similarity >= MIN_SIMILARITY:
        return Evidence.STRONG
    if (
        best_similarity is not None
        and FALLBACK_MIN_SIMILARITY <= best_similarity < MIN_SIMILARITY
        and question
        and best_chunk is not None
        and text_hit_ids is not None
        and best_chunk.chunk_id in text_hit_ids
        and len(shared_key_terms(question, best_chunk.content)) >= FALLBACK_MIN_SHARED_TERMS
    ):
        return Evidence.STRONG
    return Evidence.WEAK


def query_texts(message: str) -> list[str]:
    """The texts to embed: the message, its key terms when they differ, and the English
    rendering of any Hinglish glossary words.

    Filler words ("kitne din me kar sakte hai") pull a Hinglish question away from the
    English policy text; its key terms ("return din") alone land much closer.
    """
    texts = [message]
    terms = " ".join(key_terms(message))
    if terms and terms != message.strip().lower():
        texts.append(terms)
    rendering = english_rendering(message)
    if rendering and rendering not in texts:
        texts.append(rendering)
    return texts


async def retrieve(
    session: AsyncSession, embedder: Embedder, tenant_id: uuid.UUID, message: str
) -> Retrieval:
    # The model is CPU-bound; keep it off the event loop.
    vectors = await anyio.to_thread.run_sync(embedder.embed, query_texts(message))
    vector_lists = [
        await chunks.vector_search(session, tenant_id, vector, VECTOR_CANDIDATES)
        for vector in vectors
    ]
    text_query = build_text_query(message)
    text_hits = (
        await chunks.text_search(session, tenant_id, text_query, TEXT_CANDIDATES)
        if text_query
        else []
    )
    best_hit = None
    best = None
    for hits in vector_lists:
        if hits and (best is None or hits[0].score > best):
            best = hits[0].score
            best_hit = hits[0]
    evidence = assess_evidence(
        best,
        question=message,
        best_chunk=best_hit,
        text_hit_ids={hit.chunk_id for hit in text_hits},
    )
    # A query variant whose nearest chunk is below the evidence bar found nothing; its
    # ranking is noise and would dilute the variants that did (pure Hinglish: the raw
    # message ranks sarees first at 0.22 while its English rendering finds refunds at 0.8).
    # When the keyword fallback opens the gate, keep every variant: none reached 0.37.
    informative = [hits for hits in vector_lists if hits and hits[0].score >= MIN_SIMILARITY]
    return Retrieval(
        chunks=fuse(informative or vector_lists, text_hits)[:CONTEXT_CHUNKS],
        best_similarity=best,
        text_matches=len(text_hits),
        evidence=evidence,
    )
