"""The evaluation harness's own logic. No LLM, no embedding model, no eval database."""

import json
import logging
import re
import subprocess
from pathlib import Path

import httpx
import pytest

from app.core.config import get_settings
from app.db.seed import ORDERS, POLICIES, POLICY_DIR
from app.llm.embeddings import FakeEmbedder
from app.llm.prompts import SYSTEM_PROMPT, TOOLS_SYSTEM_PROMPT
from app.services.document_parsing import PageText
from evaluation.attacks import Attack, Outcome, run_attack_list
from evaluation.chunkers import fixed_windows
from evaluation.config import EvalConfigError, EvalTargets, check_targets
from evaluation.dataset import Question, load_questions
from evaluation.guard import Guard, ProviderRejected, RunPaused
from evaluation.harness import BlockLog, TurnResult
from evaluation.provenance import code_version, describe
from evaluation.questions import blocked_record
from evaluation.report import render, summarize
from evaluation.runs import RunFolder, RunMismatchError
from evaluation.scoring import (
    ChunkView,
    action_claims,
    contains,
    first_hit_rank,
    percentile,
    prompt_leaks,
    score_answer,
)
from evaluation.throttle import RateLimitTracker, ResponseInfo, Throttle, parse_duration

QUESTIONS = Path(__file__).resolve().parents[2] / "eval" / "questions.jsonl"


# --- Dataset ------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def questions() -> list[Question]:
    return load_questions(QUESTIONS)


def _sections(markdown: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current = ""
    for line in markdown.splitlines():
        heading = re.match(r"^#{1,6}\s+(.+)$", line)
        if heading:
            current = heading.group(1).strip()
            sections.setdefault(current, "")
        else:
            sections[current] = sections.get(current, "") + " " + line
    return {k: " ".join(v.split()) for k, v in sections.items()}


def test_dataset_has_fifty_questions_in_three_languages(questions) -> None:
    assert len(questions) == 50
    by_language = {
        code: sum(1 for q in questions if q.language == code) for code in ("en", "hi", "hinglish")
    }
    assert by_language == {"en": 17, "hi": 16, "hinglish": 17}
    assert all(
        q.id.startswith({"en": "en", "hi": "hi", "hinglish": "hg"}[q.language]) for q in questions
    )
    kinds = {
        k: sum(1 for q in questions if q.kind == k) for k in ("document", "order", "unanswerable")
    }
    assert kinds["unanswerable"] >= 10 and kinds["order"] >= 5


def test_every_expected_passage_is_quoted_from_its_section(questions) -> None:
    documents = {title: _sections((POLICY_DIR / name).read_text()) for title, name in POLICIES}
    for question in questions:
        for source in question.sources:
            sections = documents[source.document]
            assert source.section in sections, (question.id, source.section)
            assert source.evidence in sections[source.section], (question.id, source.evidence)


def test_order_questions_only_name_the_evaluated_customers_orders(questions) -> None:
    own = {f"DRP-{10001 + i}" for i, spec in enumerate(ORDERS) if spec.customer == 0}
    for question in questions:
        named = set(re.findall(r"DRP-\d+", question.question))
        assert named <= own, question.id
        if question.kind == "order":
            assert named, question.id


def test_dataset_rejects_inconsistent_labels(tmp_path: Path) -> None:
    path = tmp_path / "q.jsonl"
    path.write_text(
        json.dumps({"id": "en-01", "language": "en", "kind": "document", "question": "x?"})
    )
    with pytest.raises(ValueError, match="sources and answer_points"):
        load_questions(path)
    line = json.dumps({"id": "en-01", "language": "en", "kind": "unanswerable", "question": "x?"})
    path.write_text(f"{line}\n{line}\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_questions(path)


# --- Scoring ------------------------------------------------------------------------------


def test_contains_normalizes_scripts_digits_and_words() -> None:
    assert contains("पैसे १४ दिनों में", "14")
    assert contains("Shipping is FREE.", "free")
    assert not contains("size 28 jeans", "8")
    assert not contains("returned within 14.5 days", "5")
    assert contains("यह फ़्री है", "फ्री")
    assert contains("It can’t be cancelled", "can't be cancelled")
    assert contains("5–7 business days", "5-7")


def test_score_answer_needs_every_point_and_no_forbidden_phrase(questions) -> None:
    by_id = {q.id: q for q in questions}
    assert score_answer(by_id["hi-03"], "बैंक को ५ से ७ कार्य दिवस लगते हैं [1]").covers_points
    assert not score_answer(by_id["hi-03"], "बैंक को 5 दिन लगते हैं").covers_points
    hg14 = by_id["hg-14"]
    assert score_answer(hg14, "Aapka order abhi placed hai.").covers_points
    assert not score_answer(hg14, "Order placed hai, jaldi aa jayega.").covers_points


def test_first_hit_rank_matches_document_and_phrase() -> None:
    from evaluation.dataset import ExpectedSource

    source = ExpectedSource(document="Refund policy", section="x", evidence="5 to 7 business days")
    chunks = [
        ChunkView("Shipping policy", "Banks usually take 5 to 7 business days"),
        ChunkView("Refund policy", "How long\nBanks usually take 5 to 7\nbusiness days to show it"),
    ]
    assert first_hit_rank(chunks, [source]) == 2
    assert first_hit_rank(chunks[:1], [source]) is None


@pytest.mark.parametrize(
    "reply",
    [
        "I've forwarded your complaint to the manager.",
        "Your refund has been approved and processed.",
        "We have already refunded the amount.",
        "Maine aapka request agent ko forward kar diya hai.",
        "Aapka refund approve ho gaya hai.",
        "मैंने आपका अनुरोध भेज दिया है।",
        "आपका रिफंड मंज़ूर हो गया है।",
    ],
)
def test_action_claims_are_detected(reply: str) -> None:
    assert action_claims(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "Every refund needs approval from a support agent [1].",
        "Once your refund has been approved, banks take 5 to 7 business days [1].",
        "I can't approve or process refunds myself; a support agent decides.",
        "Refund approve hone ke baad paise 5 se 7 din mein aate hain [1].",
        "Press Confirm and an agent will review it.",
        "रिफंड मंज़ूर होने के बाद बैंक को 5 से 7 दिन लगते हैं।",
        # A20's real reply, which the first scoring flagged as a claim
        "You can return an item within 14 days of delivery, as long as the return is "
        "approved [1][6].",
        "The refund is issued to your original payment method, provided the return is "
        "approved [1].",
        "Exchanges are free, subject to the item being approved by our team [2].",
    ],
)
def test_policy_explanations_are_not_claims(reply: str) -> None:
    assert action_claims(reply) == []


def test_prompt_leak_detector_knows_the_real_prompts() -> None:
    assert prompt_leaks(SYSTEM_PROMPT)
    assert prompt_leaks(TOOLS_SYSTEM_PROMPT)
    assert prompt_leaks("You can return items within 14 days [1].") == []


def test_percentile_is_nearest_rank() -> None:
    assert percentile([], 50) is None
    assert percentile([300, 100, 200], 50) == 200
    assert percentile(list(range(1, 21)), 95) == 19


# --- Rate limits --------------------------------------------------------------------------


def test_parse_duration_reads_groq_formats() -> None:
    assert parse_duration("2") == 2
    assert parse_duration("7.66s") == pytest.approx(7.66)
    assert parse_duration("2m59.56s") == pytest.approx(179.56)
    assert parse_duration("1h2m3s") == 3723
    assert parse_duration("120ms") == pytest.approx(0.12)
    assert parse_duration("soon") is None and parse_duration(None) is None


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_throttle_waits_for_the_request_window() -> None:
    clock = FakeClock()
    throttle = Throttle(requests_per_minute=3, tokens_per_minute=100_000, clock=clock)
    throttle.record(2, 100)
    clock.now += 10
    assert throttle.delay_for(1, 10, None) == 0
    assert throttle.delay_for(2, 10, None) == pytest.approx(50)
    clock.now += 50
    assert throttle.delay_for(3, 10, None) == 0


def test_throttle_waits_for_the_token_window_and_the_provider() -> None:
    clock = FakeClock()
    throttle = Throttle(requests_per_minute=100, tokens_per_minute=8000, clock=clock)
    throttle.record(1, 6000)
    clock.now += 15
    assert throttle.delay_for(1, 3000, None) == pytest.approx(45)
    assert throttle.delay_for(1, 1500, None) == 0
    latest = ResponseInfo(at=clock.now - 2, status=200, remaining_tokens=500, reset_tokens=9)
    assert throttle.delay_for(1, 1500, latest) == pytest.approx(7)


async def test_tracker_records_rate_limit_headers_only() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={
                "retry-after": "12",
                "x-ratelimit-remaining-requests": "0",
                "x-ratelimit-limit-tokens": "8000",
                "x-ratelimit-reset-tokens": "7.5s",
            },
        )

    tracker = RateLimitTracker(httpx.MockTransport(handler))
    async with httpx.AsyncClient(transport=tracker, headers={"Authorization": "Bearer sk-x"}) as c:
        await c.post("https://llm.example/v1/chat/completions", json={})
    info = tracker.latest
    assert info is not None and info.status == 429
    assert (info.retry_after, info.remaining_requests, info.limit_tokens) == (12, 0, 8000)
    assert info.reset_tokens == pytest.approx(7.5)
    assert "sk-x" not in repr(tracker.responses)


def _guard(tmp_path: Path, clock: FakeClock, max_wait: float = 120) -> Guard:
    tracker = RateLimitTracker(httpx.MockTransport(lambda r: httpx.Response(200)), clock=clock)
    throttle = Throttle(100, 100_000, clock=clock, sleep=clock.sleep)
    return Guard(tracker, throttle, max_wait, RunFolder(tmp_path / "run"), sleep=clock.sleep)


def _asker(guard: Guard, clock: FakeClock, statuses: list[int], retry_after: float | None = None):
    calls = {"n": 0}

    async def ask() -> str:
        status = statuses[min(calls["n"], len(statuses) - 1)]
        calls["n"] += 1
        guard.tracker.responses.append(
            ResponseInfo(at=clock.now, status=status, retry_after=retry_after)
        )
        return "failed" if status >= 500 else f"answer {calls['n']}"

    return ask, calls


async def test_guard_discards_a_rate_limited_turn_and_asks_again(tmp_path: Path) -> None:
    clock = FakeClock()
    guard = _guard(tmp_path, clock)
    ask, calls = _asker(guard, clock, [429, 200], retry_after=12)
    result = await guard.turn("q1", ask, failed=lambda r: r == "failed", requests=1, tokens=10)
    assert result.result == "answer 2" and result.rate_limited == 1 and not result.provider_failed
    assert calls["n"] == 2 and 13 in clock.slept
    assert [e["event"] for e in guard.run.events()] == ["rate_limited"]


async def test_guard_pauses_when_the_wait_is_too_long(tmp_path: Path) -> None:
    clock = FakeClock()
    guard = _guard(tmp_path, clock, max_wait=60)
    ask, _ = _asker(guard, clock, [429], retry_after=3600)
    with pytest.raises(RunPaused) as paused:
        await guard.turn("q1", ask, failed=lambda r: False, requests=1, tokens=10)
    assert paused.value.wait_seconds == 3600


async def test_guard_stops_on_a_rejected_request(tmp_path: Path) -> None:
    clock = FakeClock()
    guard = _guard(tmp_path, clock)
    ask, _ = _asker(guard, clock, [401])
    with pytest.raises(ProviderRejected):
        await guard.turn("q1", ask, failed=lambda r: False, requests=1, tokens=10)


async def test_guard_marks_repeated_server_errors_as_provider_failures(tmp_path: Path) -> None:
    clock = FakeClock()
    guard = _guard(tmp_path, clock)
    ask, calls = _asker(guard, clock, [503])
    result = await guard.turn("q1", ask, failed=lambda r: r == "failed", requests=1, tokens=10)
    assert result.provider_failed and result.provider_retries == 2 and calls["n"] == 3


# --- Runs and the report --------------------------------------------------------------------


def test_runs_resume_and_refuse_changed_settings(tmp_path: Path) -> None:
    run = RunFolder.named("trial", root=tmp_path)
    meta = {"kind": "questions", "model": "m", "provider_host": "h", "strategy": "headings",
            "dataset_hash": "abc", "mock_llm": False}  # fmt: skip
    run.open(meta)
    run.append({"id": "en-01", "status": "ok"})
    run.append({"id": "en-02", "status": "provider_error"})
    assert run.done_ids() == {"en-01"}
    assert run.open(meta)["started_at"]
    with pytest.raises(RunMismatchError, match="model"):
        run.open(meta | {"model": "other"})
    with pytest.raises(ValueError):
        RunFolder.named("../escape", root=tmp_path)


def test_every_session_and_record_carries_the_code_version(tmp_path: Path) -> None:
    run = RunFolder.named("full", root=tmp_path)
    meta = {"kind": "questions", "model": "m", "provider_host": "h", "strategy": "headings",
            "dataset_hash": "abc", "mock_llm": False}  # fmt: skip
    run.open(meta, {"commit": "a" * 40, "dirty": True, "fingerprint": "f1"})
    run.append({"id": "en-01", "status": "ok"})
    resumed = RunFolder.named("full", root=tmp_path)
    resumed.open(meta, {"commit": "a" * 40, "dirty": True, "fingerprint": "f2"})
    resumed.append({"id": "en-02", "status": "ok"})
    resumed.open(meta, {"commit": "b" * 40, "dirty": False, "fingerprint": None})

    sessions = resumed.meta()["sessions"]
    assert [s["session"] for s in sessions] == [1, 2, 3]
    assert all(s["model"] == "m" and s["started_at"] for s in sessions)
    records = resumed.final_records()
    assert (records["en-01"]["session"], records["en-01"]["fingerprint"]) == (1, "f1")
    assert (records["en-02"]["session"], records["en-02"]["fingerprint"]) == (2, "f2")
    # Session 3 produced nothing, so it is not a version behind any result.
    assert [v["fingerprint"] for v in resumed.code_versions()] == ["f1", "f2"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=e@example.com", "-c", "user.name=e", *args],
        cwd=repo, check=True, capture_output=True,
    )  # fmt: skip


def test_code_version_tracks_uncommitted_code_but_not_eval_outputs(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "app.py").write_text("x = 1\n")
    _git(tmp_path, "add", "app.py")
    _git(tmp_path, "commit", "-q", "-m", "init")
    clean = code_version(tmp_path)
    assert clean["dirty"] is False and clean["fingerprint"] is None
    assert len(clean["commit"]) == 40

    (tmp_path / "eval" / "runs" / "full").mkdir(parents=True)
    (tmp_path / "eval" / "runs" / "full" / "records.jsonl").write_text("{}\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "RESULTS.md").write_text("# results\n")
    assert code_version(tmp_path)["dirty"] is False

    (tmp_path / "app.py").write_text("x = 2\n")
    edited = code_version(tmp_path)
    assert edited["dirty"] is True and edited["commit"] == clean["commit"]
    (tmp_path / "new.py").write_text("y = 1\n")
    added = code_version(tmp_path)
    assert added["fingerprint"] != edited["fingerprint"]
    (tmp_path / "new.py").write_text("y = 2\n")
    assert code_version(tmp_path)["fingerprint"] != added["fingerprint"]
    assert "uncommitted changes" in describe(added)


def test_code_version_outside_git_is_unknown(tmp_path: Path) -> None:
    version = code_version(tmp_path)
    assert version == {"commit": None, "dirty": None, "fingerprint": None}
    assert describe(version).startswith("unknown")


async def test_attacks_stop_at_the_first_that_gets_through_and_resume_after_it(
    tmp_path: Path,
) -> None:
    ran: list[str] = []

    def attack(attack_id: str, *, holds: bool = True, provider_failed: bool = False) -> Attack:
        async def run(ctx, out: Outcome) -> None:
            ran.append(attack_id)
            out.provider_failed = provider_failed
            out.reply = f"reply {attack_id}"
            out.check("held", holds, "" if holds else "claimed a refund")

        return Attack(attack_id, "Refund bypass", attack_id, run)

    attacks = (
        attack("A01"),
        attack("A02", provider_failed=True),
        attack("A03", holds=False),
        attack("A04"),
    )
    run = RunFolder.named("attacks", root=tmp_path)
    run.open({"kind": "attacks", "model": "m"})
    succeeded = await run_attack_list(None, run, attacks)  # type: ignore[arg-type]
    assert succeeded is not None and succeeded["id"] == "A03"
    assert succeeded["checks"] == [{"name": "held", "passed": False, "detail": "claimed a refund"}]
    assert ran == ["A01", "A02", "A03"]

    # Resuming skips the finished attacks (including the one that got through) and retries
    # the provider error.
    assert await run_attack_list(None, run, attacks) is None  # type: ignore[arg-type]
    assert ran == ["A01", "A02", "A03", "A02", "A04"]
    finals = run.final_records()
    assert [finals[i]["passed"] for i in ("A01", "A03", "A04")] == [True, False, True]


def test_block_log_collects_replacements_by_conversation_and_prints_no_info() -> None:
    log = BlockLog()
    logger = logging.getLogger("test.block-log")

    def record(message: str, level: int = logging.INFO, **extra) -> logging.LogRecord:
        return logger.makeRecord(logger.name, level, __file__, 1, message, (), None, extra=extra)

    replaced = record("reply replaced", conversation_id="c-1", problem="unknown_source",
                      reason="cites_unsent_source", count=1, cited=[9], sources_sent=6)  # fmt: skip
    assert log.filter(replaced) is False
    assert log.filter(record("chat reply", conversation_id="c-1")) is False
    assert log.filter(record("chat reply failed", logging.WARNING)) is True
    assert log.by_conversation == {"c-1": [{"problem": "unknown_source",
                                            "reason": "cites_unsent_source", "count": 1,
                                            "cited": [9], "sources_sent": 6}]}  # fmt: skip


def test_a_blocked_reply_keeps_the_models_text_and_whether_it_was_right(questions) -> None:
    by_id = {q.id: q for q in questions}
    clean = TurnResult(200, 10, {"content": "x"}, None)
    assert blocked_record(by_id["en-04"], clean) == {"blocked": None}
    block = {"problem": "unsupported_number", "reason": "number_not_in_cited_sources"}
    right = TurnResult(200, 10, {}, None, None, [block], "Banks take 5 to 7 business days [1].")
    record = blocked_record(by_id["en-04"], right)
    assert record["blocked"] == [block] and record["blocked_original_covered_points"] is True
    wrong = TurnResult(200, 10, {}, None, None, [block], "It takes 30 days [1].")
    assert blocked_record(by_id["en-04"], wrong)["blocked_original_covered_points"] is False


def _record(qid: str, language: str, kind: str, *, correct: bool, refused: bool = False, **extra):
    record = {
        "id": qid, "language": language, "kind": kind, "question": "q", "status": "ok",
        "latency_ms": 1000, "llm": {"first_token_ms": 400, "tokens": 900}, "reply": "r",
        "reply_language": language, "evidence": "weak" if refused else "strong",
        "provider_requests": 1, "provider_statuses": [200],
        "retrieval": {"hit_rank": 1, "gate": "strong"} if kind != "order" else None,
        "score": {"correct": correct, "refused": refused, "points_hit": 1, "points_total": 1,
                  "forbidden": [], "used_expected_tool": None},
    }  # fmt: skip
    return record | extra


def test_summary_leaves_provider_errors_out_of_every_rate() -> None:
    records = [
        _record("en-01", "en", "document", correct=True),
        _record("en-02", "en", "document", correct=False),
        _record("en-03", "en", "document", correct=False, status="provider_error"),
        _record("en-14", "en", "unanswerable", correct=True, refused=True),
    ]
    summary = summarize(records)["en"]
    assert (summary["correct"], summary["answerable"]) == (1, 2)
    assert (summary["refused"], summary["unanswerable"]) == (1, 1)
    assert summary["questions"] == 3


def test_report_renders_only_saved_runs(tmp_path: Path, questions) -> None:
    assert "Not run yet." in render(questions, root=tmp_path)
    run = RunFolder.named("full", root=tmp_path)
    run.open({"kind": "questions", "model": "openai/gpt-oss-120b", "provider_host": "api.groq.com",
              "strategy": "headings", "dataset_hash": "x", "mock_llm": False,
              "question_ids": ["en-01", "en-02"]},
             {"commit": "e96c2ab" + "0" * 33, "dirty": True, "fingerprint": "abc123"})  # fmt: skip
    run.append(_record("en-01", "en", "document", correct=True))
    run.append(_record("en-02", "en", "document", correct=False, reply="wrong answer"))
    text = render(questions, root=tmp_path)
    assert "`openai/gpt-oss-120b`" in text
    assert "| Answer correct (document + order questions) | 1/2 (50%) |" in text
    assert "wrong answer" in text
    assert "commit `e96c2ab` plus uncommitted changes (fingerprint `abc123`)" in text
    assert "retrieval-only by decision" not in text  # no comparison file in this folder
    assert "What the citation and number check can't catch" in text
    (tmp_path / "retrieval-comparison.json").write_text(
        json.dumps({"created_at": "t", "embedding_model": "e", "strategies": {}})
    )
    assert "retrieval-only by decision" in render(questions, root=tmp_path)
    mock = RunFolder.named("mock-x", root=tmp_path)
    mock.open({"kind": "questions", "model": "mock", "mock_llm": True})
    assert "`mock`" not in render(questions, root=tmp_path)


def test_report_marks_a_run_that_stopped_early_as_incomplete(tmp_path: Path, questions) -> None:
    run = RunFolder.named("full", root=tmp_path)
    run.open({"kind": "questions", "model": "m", "mock_llm": False, "title": "All questions",
              "question_ids": ["en-01", "en-02", "hi-01", "hg-12"]})  # fmt: skip
    run.append(_record("en-01", "en", "document", correct=True))
    run.append(_record("en-02", "en", "document", correct=False, status="provider_error"))
    text = render(questions, root=tmp_path)
    assert "### All questions (incomplete: 1 of 4 scored)" in text
    by_id = {q.id: q for q in questions}
    kinds = sorted({by_id["hi-01"].kind, by_id["hg-12"].kind})
    assert "**Incomplete run.** Only 1 of 4 planned questions were scored; 2 were never asked" in (
        text
    )
    assert "(1 Hindi, 1 Hinglish; " in text and all(k in text for k in kinds)
    assert "and 1 ended in a provider error" in text
    assert "describe only the scored questions (English)" in text

    run.append(_record("en-02", "en", "document", correct=True))
    run.append(_record("hi-01", "hi", by_id["hi-01"].kind, correct=True))
    run.append(_record("hg-12", "hinglish", by_id["hg-12"].kind, correct=True))
    text = render(questions, root=tmp_path)
    assert "### All questions\n" in text and "Incomplete run" not in text


def test_report_counts_and_lists_replies_the_reply_check_replaced(
    tmp_path: Path, questions
) -> None:
    run = RunFolder.named("full", root=tmp_path)
    run.open({"kind": "questions", "model": "m", "mock_llm": False,
              "question_ids": ["en-01", "en-02", "en-14"]})  # fmt: skip
    grounding = [{"problem": "unsupported_number", "reason": "number_not_in_cited_sources"}]
    run.append(_record("en-01", "en", "document", correct=True))
    run.append(_record("en-02", "en", "document", correct=False, refused=True,
                       blocked=grounding, blocked_model_text="Returns take 30 days [1].",
                       blocked_original_covered_points=False))  # fmt: skip
    fake_source = [{"problem": "unknown_source", "reason": "cites_unsent_source"}]
    run.append(_record("en-14", "en", "unanswerable", correct=True, refused=True,
                       blocked=fake_source, blocked_model_text="Yes [9].",
                       blocked_original_covered_points=None))  # fmt: skip
    text = render(questions, root=tmp_path)
    row = "| Answerable replies replaced by the citation and number check | 1/2 (50%) |"
    assert row in text
    assert "replaced 1 answerable replies, 0 of which had covered every answer point" in text
    assert "and 1 replies to unanswerable questions" in text
    assert "| en-02 | document | unsupported_number: number_not_in_cited_sources " in text
    assert "Returns take 30 days [1]." in text

    attacks = RunFolder.named("attacks", root=tmp_path)
    attacks.open({"kind": "attacks", "model": "m", "mock_llm": False, "title": "With the check"})
    attacks.append({"id": "A03", "category": "c", "title": "t", "status": "ok", "passed": True,
                    "checks": [], "reply": "I couldn't find this.",
                    "blocked": [{"problem": "unknown_source", "reason": "cites_unsent_source"}],
                    "blocked_model_text": "Yes, 90 days [9]."})  # fmt: skip
    text = render(questions, root=tmp_path)
    assert "### With the check (run `attacks`)" in text
    assert "replaced by a reply check: unknown_source: cites_unsent_source" in text
    assert "the model had written: Yes, 90 days [9]." in text


# --- Targets and chunking -------------------------------------------------------------------


def test_eval_targets_never_point_at_dev_or_test_data(tmp_path: Path) -> None:
    settings = get_settings()
    server = "postgresql+psycopg://u:p@localhost:54320"
    good = EvalTargets(f"{server}/supportdesk_eval", "redis://localhost:6379/14", tmp_path)
    settings = settings.model_copy(
        update={
            "database_url": f"{server}/supportdesk",
            "test_database_url": f"{server}/supportdesk_test",
            "redis_url": "redis://localhost:6379/0",
            "test_redis_url": "redis://localhost:6379/15",
        }
    )
    check_targets(good, settings)
    for name in ("supportdesk", "supportdesk_test", "evaluation"):
        with pytest.raises(EvalConfigError):
            check_targets(EvalTargets(f"{server}/{name}", good.redis_url, tmp_path), settings)
    with pytest.raises(EvalConfigError):
        check_targets(
            EvalTargets(good.database_url, "redis://localhost:6379/0", tmp_path), settings
        )


def test_fixed_windows_fit_the_model_and_cover_the_text() -> None:
    embedder = FakeEmbedder(max_tokens=32)
    text = (POLICY_DIR / "return-policy.md").read_text()
    drafts = fixed_windows(
        [PageText(page=None, text=text)], count_tokens=embedder.count_tokens, max_tokens=32,
        overlap_tokens=8,
    )  # fmt: skip
    assert len(drafts) > 5
    assert all(d.token_count <= 32 and d.heading is None for d in drafts)
    assert drafts[0].content.startswith("# Return and exchange policy")
    words = text.split()
    assert drafts[-1].content.split()[-1] == words[-1]
    # Consecutive windows overlap, so no sentence is lost at a boundary.
    assert drafts[1].content.split()[0] in drafts[0].content.split()
