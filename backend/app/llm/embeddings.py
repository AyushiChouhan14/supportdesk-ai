"""Text embedders.

The real model is imported lazily so the API, the test suite and CI never import torch.
"""

import hashlib
import logging
import math
import re
import threading
from collections.abc import Sequence
from typing import Any, Protocol

from app.core.config import Settings

logger = logging.getLogger(__name__)

EMBEDDING_DIMENSION = 384
# The model truncates anything longer, so chunks must fit within this many tokens,
# counting the tokenizer's special tokens.
EMBEDDING_MAX_TOKENS = 128


class Embedder(Protocol):
    dimension: int
    max_tokens: int

    def count_tokens(self, text: str) -> int: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class EmbedderUnavailableError(RuntimeError):
    """The model could not be loaded. Usually temporary (download or disk problem)."""


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str, revision: str | None = None) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # pragma: no cover - depends on the installed extras
            raise EmbedderUnavailableError(
                "sentence-transformers is not installed; install the backend 'embeddings' extra"
            ) from exc
        try:
            self._model: Any = SentenceTransformer(model_name, revision=revision, device="cpu")
        except OSError as exc:
            raise EmbedderUnavailableError(f"Could not load embedding model {model_name}") from exc
        self.dimension = int(self._model.get_embedding_dimension())
        if self.dimension != EMBEDDING_DIMENSION:
            raise RuntimeError(
                f"{model_name} produces {self.dimension}-dimensional vectors, but the database "
                f"stores {EMBEDDING_DIMENSION}. Use a matching model or add a migration."
            )
        self.max_tokens = min(int(self._model.max_seq_length), EMBEDDING_MAX_TOKENS)
        self._tokenizer = self._model.tokenizer
        # The API embeds questions from worker threads, and Hugging Face fast tokenizers
        # raise "Already borrowed" when one instance is used from two threads at once.
        self._lock = threading.Lock()

    def count_tokens(self, text: str) -> int:
        with self._lock:
            encoded = self._tokenizer(text, add_special_tokens=True, truncation=False)
        return len(encoded["input_ids"])

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        with self._lock:
            vectors = self._model.encode(
                list(texts),
                batch_size=32,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
        return [vector.tolist() for vector in vectors]


_TOKEN = re.compile(r"\w+|[^\w\s]", re.UNICODE)


class FakeEmbedder:
    """Deterministic stand-in for tests and model-free local runs.

    Counts a token per word or punctuation mark plus two special tokens, roughly like the
    real tokenizer, and hashes text into a unit vector.
    """

    def __init__(self, max_tokens: int = EMBEDDING_MAX_TOKENS) -> None:
        self.dimension = EMBEDDING_DIMENSION
        self.max_tokens = max_tokens
        self.calls: list[list[str]] = []

    def count_tokens(self, text: str) -> int:
        return len(_TOKEN.findall(text)) + 2

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        values: list[float] = []
        counter = 0
        while len(values) < self.dimension:
            digest = hashlib.sha256(f"{counter}:{text}".encode()).digest()
            values.extend((byte - 127.5) / 127.5 for byte in digest)
            counter += 1
        values = values[: self.dimension]
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        return [v / norm for v in values]


_lock = threading.Lock()
_cached: Embedder | None = None


def get_embedder(settings: Settings) -> Embedder:
    """One embedder per process; the worker loads the model on its first task."""
    global _cached
    with _lock:
        if _cached is None:
            if settings.embedding_provider == "fake":
                _cached = FakeEmbedder()
            else:
                logger.info("loading embedding model", extra={"model": settings.embedding_model})
                _cached = SentenceTransformerEmbedder(
                    settings.embedding_model, settings.embedding_model_revision
                )
        return _cached
