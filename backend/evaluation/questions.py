"""Asks the labelled questions through the real chat endpoint and scores each reply."""

import uuid
from collections.abc import Sequence
from typing import Any

from app.db.session import SessionLocal
from app.llm.embeddings import Embedder
from app.services import retrieval
from app.services.language import detect_language
from evaluation.dataset import Question
from evaluation.guard import Guard
from evaluation.harness import EvalApp, TurnResult, tenant_id
from evaluation.runs import RunFolder
from evaluation.scoring import ChunkView, first_hit_rank, score_answer

CUSTOMER = ("drapeo", "customer@drapeo.demo")
# Starting estimates of one question's provider use; replaced by observed averages.
DEFAULT_COST = {"document": (1, 2500), "unanswerable": (1, 2500), "order": (3, 6000)}


def estimate(kind: str, done: Sequence[dict[str, Any]]) -> tuple[int, int]:
    seen = [r for r in done if r.get("kind") == kind and r.get("llm")]
    if not seen:
        return DEFAULT_COST[kind]
    requests = max(r.get("provider_requests", 1) for r in seen)
    tokens = sum(r["llm"]["tokens"] for r in seen) / len(seen)
    return max(requests, 1), int(tokens * 1.25)


async def retrieval_record(
    embedder: Embedder, tenant: uuid.UUID, question: Question
) -> dict[str, Any]:
    """What retrieval finds for the question: the same call the chat makes, so the same
    chunks the model was given (when the evidence check passed)."""
    async with SessionLocal() as session:
        found = await retrieval.retrieve(session, embedder, tenant, question.question)
    views = [ChunkView(c.title, c.content) for c in found.chunks]
    return {
        "best_similarity": round(found.best_similarity or 0.0, 4),
        "gate": found.evidence.value,
        "hit_rank": first_hit_rank(views, question.sources) if question.sources else None,
        "top": [
            {
                "title": c.title,
                "heading": c.heading,
                "similarity": round(c.similarity, 4) if c.similarity is not None else None,
            }
            for c in found.chunks
        ],
    }


def score_record(question: Question, turn: TurnResult, tool_calls: list[dict]) -> dict[str, Any]:
    message = turn.message or {}
    reply = message.get("content") or ""
    evidence = message.get("evidence")
    refused = evidence == "weak"
    answer = score_answer(question, reply) if question.answer_points else None
    cited_hit = None
    if question.sources:
        cited = [
            ChunkView(s["title"], s["excerpt"]) for s in message.get("sources", []) if s["cited"]
        ]
        cited_hit = first_hit_rank(cited, question.sources) is not None
    used_expected_tool = None
    if question.tools:
        used_expected_tool = any(
            c["name"] in question.tools and c["status"] == "ok" for c in tool_calls
        )
    if question.kind == "document":
        correct = evidence == "strong" and answer is not None and answer.covers_points
    elif question.kind == "order":
        correct = (
            evidence == "tools"
            and bool(used_expected_tool)
            and answer is not None
            and answer.covers_points
        )
    else:
        correct = refused
    return {
        "reply": reply,
        "evidence": evidence,
        "message_status": message.get("status"),
        "reply_language": detect_language(reply).value if reply else None,
        "sources": [
            {"title": s["title"], "heading": s["heading"], "cited": s["cited"]}
            for s in message.get("sources", [])
        ],
        "tool_calls": tool_calls,
        "proposal": message.get("proposal") is not None,
        "score": {
            "correct": correct,
            "refused": refused,
            "points_hit": answer.points_hit if answer else None,
            "points_total": answer.points_total if answer else None,
            "forbidden": list(answer.forbidden) if answer else [],
            "cited_expected_source": cited_hit,
            "used_expected_tool": used_expected_tool,
        },
    }


GROUNDING_PROBLEMS = ("unknown_source", "unsupported_number")


def blocked_record(question: Question, turn: TurnResult) -> dict[str, Any]:
    """Which reply checks replaced the reply, what the model had written, and whether
    that text would have covered every answer point (a sign the block was a false one)."""
    if not turn.blocks:
        return {"blocked": None}
    original = score_answer(question, turn.model_text or "") if question.answer_points else None
    return {
        "blocked": turn.blocks,
        "blocked_model_text": turn.model_text,
        "blocked_original_covered_points": original.covers_points if original else None,
    }


async def run_questions(
    app: EvalApp, guard: Guard, run: RunFolder, questions: Sequence[Question], strategy: str
) -> int:
    """Asks every question the run hasn't finished. Returns how many it finished now."""
    customer = await app.user(*CUSTOMER)
    tenant = await tenant_id(CUSTOMER[0])
    done = run.done_ids()
    finished = 0
    for question in questions:
        if question.id in done:
            continue
        records = list(run.final_records().values())
        requests, tokens = estimate(question.kind, records)
        print(f"  {question.id} [{question.language}/{question.kind}] ...", end="", flush=True)
        guarded = await guard.turn(
            question.id,
            lambda q=question: app.ask(customer, q.question),
            failed=lambda t: t.http_status == 200 and t.failed,
            requests=requests,
            tokens=tokens,
        )
        turn = guarded.result
        message_id = (turn.message or {}).get("id")
        tool_calls, usage = await app.message_details(message_id) if message_id else ([], None)
        guard.settle(len(guarded.responses), usage["tokens"] if usage else 0)
        record: dict[str, Any] = {
            "id": question.id,
            "language": question.language,
            "kind": question.kind,
            "question": question.question,
            "strategy": strategy,
            "status": "provider_error" if guarded.provider_failed else "ok",
            "http_status": turn.http_status,
            "error": turn.error,
            "latency_ms": turn.latency_ms,
            "llm": usage,
            "provider_requests": len(guarded.responses),
            "provider_statuses": [r.status for r in guarded.responses],
            "rate_limited_attempts": guarded.rate_limited,
            "provider_retries": guarded.provider_retries,
            "retrieval": await retrieval_record(app.embedder, tenant, question)
            if question.kind != "order"
            else None,
        }
        record |= score_record(question, turn, tool_calls)
        record |= blocked_record(question, turn)
        run.append(record)
        finished += 1
        verdict = (
            "provider error"
            if guarded.provider_failed
            else ("correct" if record["score"]["correct"] else "WRONG")
        )
        if turn.blocks:
            verdict += f", reply replaced ({', '.join(b['problem'] for b in turn.blocks)})"
        print(f" {verdict} ({turn.latency_ms} ms)")
    return finished
