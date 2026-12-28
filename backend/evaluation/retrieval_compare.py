"""Retrieval-only comparison of the two chunking strategies. No LLM calls, so it costs
nothing against the provider's limits and is exactly repeatable."""

import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select

from app.core.config import Settings
from app.db.session import SessionLocal
from app.llm.embeddings import Embedder
from app.models import Chunk
from evaluation.chunkers import STRATEGIES
from evaluation.config import RUNS_DIR
from evaluation.dataset import Question
from evaluation.harness import rechunk, tenant_id
from evaluation.provenance import code_version
from evaluation.questions import retrieval_record
from evaluation.runs import now_iso

COMPARISON_PATH = RUNS_DIR / "retrieval-comparison.json"


async def compare(
    settings: Settings, embedder: Embedder, questions: Sequence[Question], dataset: str
) -> dict[str, Any]:
    tenant = await tenant_id("drapeo")
    strategies: dict[str, Any] = {}
    try:
        for strategy in STRATEGIES:
            await rechunk(settings, embedder, strategy)
            async with SessionLocal() as session:
                count, mean_tokens = (
                    await session.execute(
                        select(func.count(), func.avg(Chunk.token_count)).where(
                            Chunk.tenant_id == tenant
                        )
                    )
                ).one()
            rows = []
            for question in questions:
                if question.kind == "order":
                    continue
                found = await retrieval_record(embedder, tenant, question)
                rows.append(
                    {
                        "id": question.id,
                        "language": question.language,
                        "kind": question.kind,
                        "gate": found["gate"],
                        "best_similarity": found["best_similarity"],
                        "hit_rank": found["hit_rank"],
                    }
                )
            strategies[strategy] = {
                "chunks": count,
                "mean_tokens": round(float(mean_tokens or 0), 1),
                "rows": rows,
            }
    finally:
        await rechunk(settings, embedder, "headings")
    result = {
        "created_at": now_iso(),
        "dataset_hash": dataset,
        "embedding_model": settings.embedding_model,
        "code": code_version(),
        "strategies": strategies,
    }
    COMPARISON_PATH.parent.mkdir(parents=True, exist_ok=True)
    COMPARISON_PATH.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    return result
