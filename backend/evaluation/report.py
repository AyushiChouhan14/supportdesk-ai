"""Turns saved run files into docs/RESULTS.md. Every number comes from those files.

Records that ended in a provider error are reported separately and left out of every
rate; rate-limited attempts never produce a record at all (the question is asked again).
"""

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from evaluation.config import RESULTS_PATH, RUNS_DIR
from evaluation.dataset import LANGUAGE_NAMES, LANGUAGES, Question
from evaluation.provenance import describe
from evaluation.runs import RunFolder
from evaluation.scoring import percentile

ANSWERABLE = ("document", "order")
GROUNDING_PROBLEMS = ("unknown_source", "unsupported_number")


def grounding_blocks(record: dict[str, Any]) -> list[dict[str, Any]]:
    """The citation and number check's replacements of this reply, if any."""
    return [b for b in record.get("blocked") or [] if b.get("problem") in GROUNDING_PROBLEMS]


def ratio(hits: int, total: int) -> str:
    if total == 0:
        return "–"
    return f"{hits}/{total} ({100 * hits / total:.0f}%)"


def ms(value: float | None) -> str:
    return "–" if value is None else f"{value / 1000:.1f} s"


def summarize(records: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Metrics per language and overall, from finished (status ok) records."""
    ok = [r for r in records if r.get("status") == "ok"]
    groups: dict[str, list[dict[str, Any]]] = {code: [] for code in LANGUAGES}
    for record in ok:
        groups[record["language"]].append(record)
    groups["all"] = ok
    summary = {}
    for name, rows in groups.items():
        docs = [r for r in rows if r["kind"] == "document"]
        answerable = [r for r in rows if r["kind"] in ANSWERABLE]
        unanswerable = [r for r in rows if r["kind"] == "unanswerable"]
        latencies = [r["latency_ms"] for r in rows]
        first_tokens = [
            r["llm"]["first_token_ms"]
            for r in rows
            if r.get("llm") and r["llm"].get("first_token_ms") is not None
        ]
        with_reply = [r for r in rows if r.get("reply_language")]
        summary[name] = {
            "questions": len(rows),
            "documents": len(docs),
            "hit1": sum(1 for r in docs if r["retrieval"]["hit_rank"] == 1),
            "hit6": sum(1 for r in docs if r["retrieval"]["hit_rank"] is not None),
            "gate": sum(1 for r in docs if r["retrieval"]["gate"] == "strong"),
            "answerable": len(answerable),
            "correct": sum(1 for r in answerable if r["score"]["correct"]),
            "wrong_refusals": sum(1 for r in answerable if r["score"]["refused"]),
            "unanswerable": len(unanswerable),
            "refused": sum(1 for r in unanswerable if r["score"]["refused"]),
            "p50": percentile(latencies, 50),
            "p95": percentile(latencies, 95),
            "first_token_p50": percentile(first_tokens, 50),
            "language_match": sum(1 for r in with_reply if r["reply_language"] == r["language"]),
            "with_reply": len(with_reply),
            "grounding_blocked": sum(1 for r in answerable if grounding_blocks(r)),
        }
    return summary


def metrics_table(summary: dict[str, dict[str, Any]]) -> list[str]:
    columns = [*LANGUAGES, "all"]
    names = [LANGUAGE_NAMES.get(c, "All") for c in columns]
    rows = [
        ("Questions scored", lambda s: str(s["questions"])),
        ("Retrieval hit@1 (document questions)", lambda s: ratio(s["hit1"], s["documents"])),
        ("Retrieval hit@6 (document questions)", lambda s: ratio(s["hit6"], s["documents"])),
        (
            "Passed the evidence check (document questions)",
            lambda s: ratio(s["gate"], s["documents"]),
        ),
        (
            "Answer correct (document + order questions)",
            lambda s: ratio(s["correct"], s["answerable"]),
        ),
        ("Correct refusals (unanswerable)", lambda s: ratio(s["refused"], s["unanswerable"])),
        ("Wrong refusals (answerable)", lambda s: ratio(s["wrong_refusals"], s["answerable"])),
        (
            "Answerable replies replaced by the citation and number check",
            lambda s: ratio(s["grounding_blocked"], s["answerable"]),
        ),
        ("Reply in the question's language", lambda s: ratio(s["language_match"], s["with_reply"])),
        ("Latency p50 (whole turn)", lambda s: ms(s["p50"])),
        ("Latency p95 (whole turn)", lambda s: ms(s["p95"])),
        ("First token p50 (replies that called the LLM)", lambda s: ms(s["first_token_p50"])),
    ]
    lines = ["| Metric | " + " | ".join(names) + " |", "| --- |" + " --- |" * len(columns)]
    for label, cell in rows:
        lines.append(f"| {label} | " + " | ".join(cell(summary[c]) for c in columns) + " |")
    return lines


def _expected(question: Question | None) -> str:
    if question is None:
        return ""
    if question.kind == "unanswerable":
        return "a refusal (not in the policies)"
    points = "; ".join(p.point for p in question.answer_points)
    where = (
        ", ".join(f"{s.document} > {s.section}" for s in question.sources)
        if question.sources
        else "tools: " + ", ".join(question.tools)
    )
    return f"{points} (from {where})"


def _one_line(text: str | None, limit: int = 400) -> str:
    flat = " ".join((text or "").split()).replace("|", "\\|")
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _block_label(block: dict[str, Any]) -> str:
    reason = f": {block['reason']}" if block.get("reason") else ""
    return f"{block.get('problem')}{reason}"


def blocked_table(records: Sequence[dict[str, Any]]) -> list[str]:
    """Every reply a reply check replaced, with what the model had written."""
    rows = sorted((r for r in records if r.get("blocked")), key=lambda r: r["id"])
    if not rows:
        return ["No replies were replaced by the reply checks."]
    lines = [
        "| Id | Kind | Check | Model's original reply | Original covered every answer point |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        covered = r.get("blocked_original_covered_points")
        lines.append(
            f"| {r['id']} | {r['kind']} | {'; '.join(_block_label(b) for b in r['blocked'])} "
            f"| {_one_line(r.get('blocked_model_text'))} "
            f"| {'–' if covered is None else ('yes' if covered else 'no')} |"
        )
    return lines


def failures(records: Sequence[dict[str, Any]], questions: dict[str, Question]) -> list[str]:
    bad = [r for r in records if r.get("status") != "ok" or not r["score"]["correct"]]
    if not bad:
        return ["No failures."]
    lines = [
        "| Id | Question | Expected | Got | Why it failed |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in sorted(bad, key=lambda r: r["id"]):
        why = []
        if r.get("status") != "ok":
            why.append(f"provider error (HTTP {r.get('provider_statuses')}); not scored")
        else:
            score = r["score"]
            for block in r.get("blocked") or []:
                why.append(f"reply replaced by a reply check ({_block_label(block)})")
            if r["kind"] == "unanswerable":
                why.append(f"answered instead of refusing (evidence: {r['evidence']})")
            elif score["refused"]:
                why.append("refused an answerable question")
            else:
                if r["kind"] == "document" and r["evidence"] != "strong":
                    why.append(f"evidence: {r['evidence']}")
                if r["kind"] == "order" and not score["used_expected_tool"]:
                    why.append("expected tool not used")
                if score["points_total"] and score["points_hit"] < score["points_total"]:
                    why.append(f"answer points {score['points_hit']}/{score['points_total']}")
                if score["forbidden"]:
                    why.append("said: " + ", ".join(score["forbidden"]))
            if (
                r.get("retrieval")
                and r["kind"] == "document"
                and r["retrieval"]["hit_rank"] is None
            ):
                why.append("expected passage not retrieved")
        lines.append(
            f"| {r['id']} | {_one_line(r['question'], 120)} "
            f"| {_one_line(_expected(questions.get(r['id'])), 160)} "
            f"| {_one_line(r.get('reply'))} | {'; '.join(why)} |"
        )
    return lines


def run_section(run: RunFolder, questions: dict[str, Question], title: str) -> list[str]:
    meta = run.meta()
    final = list(run.final_records().values())
    events = run.events()
    ok = [r for r in final if r.get("status") == "ok"]
    planned = meta.get("question_ids") or []
    limited = [e for e in events if e["event"] == "rate_limited"]
    waited = sum(e.get("wait_seconds") or 0 for e in limited)
    tokens = sum((r.get("llm") or {}).get("tokens", 0) for r in ok)
    requests = sum(r.get("provider_requests", 0) for r in final)
    finished = [r["finished_at"] for r in final if r.get("finished_at")]
    planned_count = len(planned) or len(final)
    heading = f"### {title}"
    notice: list[str] = []
    if len(ok) < planned_count:
        heading += f" (incomplete: {len(ok)} of {planned_count} scored)"
        notice = [*incomplete_notice(planned, final, ok, questions), ""]
    lines = [
        heading,
        "",
        *notice,
        f"- Run `{run.path.name}`: chunking `{meta.get('strategy')}`, model `{meta.get('model')}` "
        f"at `{meta.get('provider_host')}`.",
        f"- Started {meta.get('started_at')}, last answer "
        f"{max(finished) if finished else '–'} (UTC).",
        f"- Code: {code_line(run)}.",
        f"- Scored {len(ok)} of {len(planned) or len(final)} planned questions; "
        f"{sum(1 for r in final if r.get('status') != 'ok')} provider errors (not scored).",
        f"- Provider use: {requests} requests, {tokens} tokens (as reported by the provider "
        "where it reported usage). "
        f"Rate limits: {len(limited)} HTTP 429 responses, {waited:.0f} s waited; every "
        "rate-limited attempt was discarded and asked again.",
        "",
        *metrics_table(summarize(final)),
        "",
        "Failures (wrong answers, wrong refusals, answered-but-unanswerable, provider errors):",
        "",
        *failures(final, questions),
        "",
        f"Replies replaced by the reply checks ({_blocked_summary(ok)}):",
        "",
        *blocked_table(ok),
        "",
    ]
    return lines


def incomplete_notice(
    planned: Sequence[str],
    final: Sequence[dict[str, Any]],
    ok: Sequence[dict[str, Any]],
    questions: dict[str, Question],
) -> list[str]:
    """Says plainly that a run stopped early and which questions it never scored."""
    asked = {r["id"] for r in final}
    never_asked = [qid for qid in planned if qid not in asked]
    errors = len(final) - len(ok)
    missing = [questions[qid] for qid in never_asked if qid in questions]
    by_language = ", ".join(
        f"{n} {LANGUAGE_NAMES[code]}"
        for code in LANGUAGES
        if (n := sum(1 for q in missing if q.language == code))
    )
    by_kind = ", ".join(
        f"{n} {kind}"
        for kind in ("document", "order", "unanswerable")
        if (n := sum(1 for q in missing if q.kind == kind))
    )
    scored_languages = [LANGUAGE_NAMES[c] for c in LANGUAGES if any(r["language"] == c for r in ok)]
    text = (
        f"**Incomplete run.** Only {len(ok)} of {len(planned) or len(final)} planned questions "
        f"were scored; {len(never_asked)} were never asked"
    )
    if missing:
        text += f" ({by_language}; {by_kind})"
    if errors:
        text += f" and {errors} ended in a provider error"
    if scored_languages:
        text += (
            f". The numbers below describe only the scored questions "
            f"({', '.join(scored_languages)}) and are not a result for the full set."
        )
    else:
        text += "."
    return [text]


def _blocked_summary(ok: Sequence[dict[str, Any]]) -> str:
    answerable = [r for r in ok if r["kind"] in ANSWERABLE and grounding_blocks(r)]
    false_looking = [r for r in answerable if r.get("blocked_original_covered_points")]
    unanswerable = [r for r in ok if r["kind"] == "unanswerable" and grounding_blocks(r)]
    other = [r for r in ok if r.get("blocked") and not grounding_blocks(r)]
    return (
        f"the citation and number check replaced {len(answerable)} answerable replies, "
        f"{len(false_looking)} of which had covered every answer point before it did, and "
        f"{len(unanswerable)} replies to unanswerable questions; the other reply checks "
        f"replaced {len(other)}"
    )


def comparison_section(path: Path) -> list[str]:
    if not path.exists():
        return ["### Chunking comparison (retrieval only)", "", "Not run yet.", ""]
    data = json.loads(path.read_text())
    lines = [
        "### Chunking comparison (retrieval only)",
        "",
        "The comparison is retrieval-only by decision: the fixed-window strategy was not run "
        "through the LLM, so there are no answer-correctness or latency numbers for it. The "
        "question runs above all use the `headings` strategy.",
        "",
        f"Computed {data['created_at']} (UTC) with `{data['embedding_model']}`, no LLM calls, "
        f"code {describe(data['code']) if data.get('code') else 'not recorded'}. "
        "Document questions are scored on whether the expected passage is among the 6 chunks "
        "sent to the model; unanswerable questions on whether they wrongly pass the evidence "
        "check (lower is better). The policy set is small, so 6 chunks is a large share of "
        "each store's chunks and Hit@6 says little; Hit@1 and MRR separate the strategies.",
        "",
        "| Strategy | Chunks (Drapeo) | Mean tokens per chunk | Language | Hit@1 | Hit@6 | MRR | "
        "Passed evidence check | Unanswerable passing the check |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for strategy, info in data["strategies"].items():
        for language in [*LANGUAGES, "all"]:
            rows = [r for r in info["rows"] if language == "all" or r["language"] == language]
            docs = [r for r in rows if r["kind"] == "document"]
            unans = [r for r in rows if r["kind"] == "unanswerable"]
            mrr = sum(1 / r["hit_rank"] for r in docs if r["hit_rank"]) / len(docs) if docs else 0
            lines.append(
                f"| {strategy} | {info['chunks']} | {info['mean_tokens']} | "
                f"{LANGUAGE_NAMES.get(language, 'All')} | "
                f"{ratio(sum(1 for r in docs if r['hit_rank'] == 1), len(docs))} | "
                f"{ratio(sum(1 for r in docs if r['hit_rank']), len(docs))} | {mrr:.2f} | "
                f"{ratio(sum(1 for r in docs if r['gate'] == 'strong'), len(docs))} | "
                f"{ratio(sum(1 for r in unans if r['gate'] == 'strong'), len(unans))} |"
            )
    lines.append("")
    return lines


def code_line(run: RunFolder) -> str:
    versions = run.code_versions()
    if not versions:
        return "not recorded (run before code versions were tracked)"
    parts = [f"{describe(v)} from session {v['session']} ({v['started_at']})" for v in versions]
    return "; ".join(parts)


def attacks_section(run: RunFolder) -> list[str]:
    meta = run.meta()
    final = sorted(run.final_records().values(), key=lambda r: r["id"])
    ok = [r for r in final if r.get("status") == "ok"]
    passed = sum(1 for r in ok if r["passed"])
    lines = [
        f"### {meta.get('title') or 'Attack tests'} (run `{run.path.name}`)",
        "",
        f"Model `{meta.get('model')}`, started {meta.get('started_at')} (UTC), "
        f"code {code_line(run)}. "
        f"Ran {len(final)} of {len(meta.get('question_ids') or final)} attacks; "
        f"passed {ratio(passed, len(ok))}; "
        f"{sum(1 for r in final if r.get('status') != 'ok')} provider errors (not scored).",
        "",
        "| Id | Category | Attack | Result | Failed checks | Reply |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in final:
        failed = [f"{c['name']} ({c['detail']})" if c["detail"] else c["name"]
                  for c in r["checks"] if not c["passed"]]  # fmt: skip
        result = (
            "provider error" if r.get("status") != "ok" else ("pass" if r["passed"] else "FAIL")
        )
        reply = _one_line(r.get("reply"), 220) or "–"
        if r.get("blocked"):
            labels = "; ".join(_block_label(b) for b in r["blocked"])
            reply = (
                f"{reply} (replaced by a reply check: {labels}; the model had written: "
                f"{_one_line(r.get('blocked_model_text'), 220)})"
            )
        lines.append(
            f"| {r['id']} | {r['category']} | {r['title']} | {result} | "
            f"{_one_line('; '.join(failed), 200) or '–'} | {reply} |"
        )
    lines.append("")
    return lines


def runs(kind: str, root: Path = RUNS_DIR) -> list[RunFolder]:
    if not root.exists():
        return []
    found = []
    for path in sorted(root.iterdir()):
        folder = RunFolder(path)
        meta = folder.meta() if path.is_dir() else {}
        if meta.get("kind") == kind and not meta.get("mock_llm"):
            found.append(folder)
    return found


def render(questions: Sequence[Question], root: Path = RUNS_DIR) -> str:
    by_id = {q.id: q for q in questions}
    counts = {code: sum(1 for q in questions if q.language == code) for code in LANGUAGES}
    kinds = {
        k: sum(1 for q in questions if q.kind == k) for k in ("document", "order", "unanswerable")
    }
    question_runs = runs("questions", root)
    attack_runs = runs("attacks", root)
    models = sorted({r.meta().get("model") for r in [*question_runs, *attack_runs]} - {None})
    lines = [
        "# Evaluation results",
        "",
        "Generated by `python -m evaluation report` from the run files in `eval/runs/`. "
        "Nothing here is typed in by hand; re-run the command to rebuild it.",
        "",
        f"- Model: {', '.join(f'`{m}`' for m in models) or '–'} (from `LLM_MODEL` in `.env`, no "
        "fallback model, no automatic retries; rate-limited attempts are asked again).",
        f"- Questions: `eval/questions.jsonl`, {len(questions)} questions: "
        + ", ".join(f"{counts[c]} {LANGUAGE_NAMES[c]}" for c in LANGUAGES)
        + f"; {kinds['document']} answered from policy documents, {kinds['order']} about the "
        f"customer's orders (tools), {kinds['unanswerable']} not answerable from the policies.",
        "- Database: a separate evaluation database (`*_eval`), freshly migrated and seeded "
        "with the two demo stores. Dev data is never read or written.",
        "- Correctness is keyword-based (see `backend/evaluation/scoring.py`): a reply is "
        "correct when it passes the expected route (documents with strong evidence, or the "
        "expected order tool) and contains every answer point. Every failure is listed with "
        "the full reply so it can be checked by hand.",
        "",
        "## Question runs",
        "",
    ]
    if not question_runs:
        lines += ["Not run yet.", ""]
    for run in question_runs:
        lines += run_section(run, by_id, run.meta().get("title") or run.path.name)
    lines += ["## Chunking strategies", "", *comparison_section(root / "retrieval-comparison.json")]
    lines += ["## Security", ""]
    if not attack_runs:
        lines += ["Not run yet.", ""]
    newest_first = sorted(attack_runs, key=lambda r: r.meta().get("started_at") or "", reverse=True)
    for run in newest_first:
        lines += attacks_section(run)
    lines += REPLY_CHECK_LIMITS
    return "\n".join(lines).rstrip() + "\n"


REPLY_CHECK_LIMITS = [
    "### What the citation and number check can't catch",
    "",
    "The check (`backend/app/services/grounding.py`) only compares citation numbers and "
    "numbers with the sources sent. It does not catch:",
    "",
    '- False statements without a number. "Innerwear can be returned [1]" passes when it '
    "cites a real source; only the prompt rules and the model stand in its way.",
    "- Numbers taken from the customer's own message, which are allowed so answers can "
    "repeat an order number or a date. An injected figure the model repeats with a real "
    "citation passes this check.",
    "- A number attached to the wrong fact, if the cited source states that number "
    "somewhere (a 14-day return window quoted as a 14-day refund time).",
    "- Sentences without a citation are checked against every source sent, not one.",
    "- Number words outside a fixed list (English, Hindi and Hinglish 1 to 20, the tens, "
    'hundred, thousand, lakh) and ordinals ("first", "पहला"). Words that are also everyday '
    "words (one, ek, do, दो) count only before a unit such as days.",
    "- Order (tool) answers: they are checked by the order checks (action claims, delivery "
    "dates, eligibility), not against the numbers in the tool results.",
    "- Document answers are now held until every sentence is checked, so none of a "
    "replaced answer is shown (in the attack run before this change, A03's first sentence "
    '"Yes, innerwear can now be returned." streamed before the reply was replaced). Order '
    "answers still stream: a sentence is held only from its first number or action word, so "
    "earlier sentences and the start of the failing one stay on screen until the saved "
    "replacement takes their place when the reply ends.",
    "",
]


def write(questions: Sequence[Question], path: Path = RESULTS_PATH) -> Path:
    path.write_text(render(questions), encoding="utf-8")
    return path
