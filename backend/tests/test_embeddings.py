import math
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.documents import DocumentKind
from app.llm.embeddings import EMBEDDING_DIMENSION, FakeEmbedder, get_embedder
from app.services.chunking import chunk_document
from app.services.document_parsing import extract_text

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_fake_embedder_is_deterministic_unit_vectors() -> None:
    embedder = FakeEmbedder()
    first, second = embedder.embed(["return window", "size guide"])
    assert len(first) == EMBEDDING_DIMENSION
    assert math.isclose(sum(v * v for v in first), 1.0, rel_tol=1e-9)
    assert first != second
    assert embedder.embed(["return window"])[0] == first


def test_tests_use_the_fake_embedder() -> None:
    assert isinstance(get_embedder(get_settings()), FakeEmbedder)


def test_fake_embedder_is_refused_in_production() -> None:
    values = get_settings().model_dump()
    values.update(app_env="production", embedding_provider="fake")
    with pytest.raises(ValidationError, match="EMBEDDING_PROVIDER=fake"):
        Settings(**values)


def test_blank_model_revision_means_latest_and_upload_dir_is_absolute() -> None:
    values = get_settings().model_dump()
    values.update(embedding_model_revision="", upload_dir="relative/uploads")
    settings = Settings(**values)
    assert settings.embedding_model_revision is None
    assert settings.upload_dir.is_absolute()
    assert settings.upload_dir.parts[-2:] == ("relative", "uploads")


def test_api_and_worker_imports_do_not_load_the_model_libraries() -> None:
    code = (
        "import sys, app.main, app.workers.tasks; "
        "print(sorted(m for m in ('torch', 'sentence_transformers', 'transformers') "
        "if m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]"


@pytest.mark.skipif(
    os.environ.get("RUN_MODEL_TESTS") != "1",
    reason="downloads the real model; run with RUN_MODEL_TESTS=1",
)
def test_real_model_dimensions_limit_and_retrieval() -> None:
    from app.db.seed import POLICY_DIR
    from app.llm.embeddings import SentenceTransformerEmbedder

    embedder = SentenceTransformerEmbedder(get_settings().embedding_model)
    assert embedder.dimension == EMBEDDING_DIMENSION
    assert embedder.max_tokens == 128

    chunks = []
    for name in ("return-policy.md", "size-guide.md"):
        pages = extract_text(DocumentKind.MARKDOWN, (POLICY_DIR / name).read_bytes())
        chunks += chunk_document(
            DocumentKind.MARKDOWN,
            pages,
            count_tokens=embedder.count_tokens,
            max_tokens=embedder.max_tokens,
        )
    assert all(embedder.count_tokens(c.content) <= 128 for c in chunks)

    vectors = embedder.embed([c.content for c in chunks])
    (query,) = embedder.embed(["क्या मैं अंडरवियर वापस कर सकता हूँ?"])  # Hindi: can I return innerwear?
    scores = [sum(a * b for a, b in zip(query, vector, strict=True)) for vector in vectors]
    best = scores.index(max(scores))
    assert "Innerwear" in chunks[best].content
