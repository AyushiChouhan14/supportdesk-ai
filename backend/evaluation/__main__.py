"""Command line: python -m evaluation <command>. Run from backend/.

  setup       recreate the evaluation database, seed it, chunk the policies
  retrieval   compare the two chunking strategies on retrieval alone (no LLM)
  questions   ask the labelled questions (real LLM unless --mock-llm)
  attacks     run the 20 attack tests (real LLM unless --mock-llm)
  report      write docs/RESULTS.md from the saved runs

Runs resume: run the same command again and finished items are skipped.
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from app.core.config import Settings, get_settings
from evaluation.config import (
    QUESTIONS_PATH,
    EvalConfigError,
    EvalSettings,
    prepare_environment,
    resolve_targets,
)
from evaluation.dataset import Question, dataset_hash, load_questions

# Seeded orders are dated relative to the seed; after this long the order questions'
# expected answers (a 5-day-old delivery being returnable) stop holding.
MAX_SEED_AGE = timedelta(days=7)
EXIT_PAUSED = 75
EXIT_ATTACK_SUCCEEDED = 3


def _select(questions: list[Question], args: argparse.Namespace) -> list[Question]:
    chosen = questions
    if args.ids:
        wanted = [i.strip() for i in args.ids.split(",") if i.strip()]
        unknown = set(wanted) - {q.id for q in questions}
        if unknown:
            raise SystemExit(f"Unknown question ids: {sorted(unknown)}")
        chosen = [q for q in questions if q.id in wanted]
    if args.kinds:
        kinds = set(args.kinds.split(","))
        chosen = [q for q in chosen if q.kind in kinds]
    if args.limit:
        chosen = chosen[: args.limit]
    return chosen


def _run_meta(settings: Settings, args: argparse.Namespace, kind: str, seeded_at: str) -> dict:
    return {
        "kind": kind,
        "title": args.title,
        "model": "mock" if args.mock_llm else settings.llm_model,
        "provider_host": "mock" if args.mock_llm else urlsplit(settings.llm_base_url or "").netloc,
        "strategy": getattr(args, "strategy", "headings"),
        "dataset_hash": dataset_hash(QUESTIONS_PATH),
        "mock_llm": args.mock_llm,
        "seeded_at": seeded_at,
        "embedding_model": settings.embedding_model,
        "max_output_tokens": settings.llm_max_output_tokens,
        "temperature": settings.llm_temperature,
    }


def _seeded_at() -> str:
    from evaluation.harness import read_state

    seeded = read_state().get("seeded_at")
    if not seeded:
        raise EvalConfigError(
            "The evaluation database isn't set up. Run: python -m evaluation setup"
        )
    if datetime.now(UTC) - datetime.fromisoformat(seeded) > MAX_SEED_AGE:
        raise EvalConfigError(
            "The evaluation data was seeded over 7 days ago, so order dates no longer match "
            "the expected answers. Run setup again and start a new --run."
        )
    return seeded


async def setup(settings: Settings, targets) -> None:
    from evaluation import harness

    print(f"Recreating database {targets.database_name!r} ...")
    harness.reset_database(targets)
    await harness.seed_database(settings)
    print("Seeded the demo stores. Loading the embedding model and chunking the policies ...")
    embedder = harness.load_embedder(settings)
    counts = await harness.rechunk(settings, embedder, "headings")
    print(f"Ready: {counts} chunks (strategy 'headings').")


async def compare_retrieval(settings: Settings) -> None:
    from evaluation import harness, retrieval_compare
    from evaluation.report import comparison_section

    _seeded_at()
    questions = load_questions(QUESTIONS_PATH)
    embedder = harness.load_embedder(settings)
    await retrieval_compare.compare(settings, embedder, questions, dataset_hash(QUESTIONS_PATH))
    print("\n".join(comparison_section(retrieval_compare.COMPARISON_PATH)))


async def run_llm(settings: Settings, eval_settings: EvalSettings, args, kind: str) -> int:
    from evaluation import harness
    from evaluation.guard import Guard, ProviderRejected, RunPaused
    from evaluation.provenance import code_version, describe
    from evaluation.runs import RunFolder
    from evaluation.throttle import Throttle

    seeded_at = _seeded_at()
    if args.mock_llm and not args.run.startswith("mock-"):
        raise SystemExit("Runs with --mock-llm must be named mock-...; reports skip them.")
    run = RunFolder.named(args.run)
    meta = _run_meta(settings, args, kind, seeded_at)
    version = code_version()
    earlier = run.meta().get("sessions") or []
    if earlier and any(
        (s.get("commit"), s.get("fingerprint")) != (version["commit"], version["fingerprint"])
        for s in earlier
    ):
        print(
            f"Warning: the code changed since this run started; now {describe(version)}. "
            "RESULTS.md will list every version that produced results."
        )
    embedder = harness.load_embedder(settings)
    strategy = meta["strategy"]
    await harness.rechunk(settings, embedder, strategy)
    llm, tracker = harness.build_llm(settings, mock_llm=args.mock_llm)
    throttle = Throttle(
        eval_settings.eval_requests_per_minute, eval_settings.eval_tokens_per_minute
    )
    guard = Guard(tracker, throttle, eval_settings.eval_max_wait_seconds, run)
    print(
        f"Run {args.run!r}: model {meta['model']} at {meta['provider_host']}, chunking "
        f"{strategy}, throttle {throttle.requests_per_minute} requests and "
        f"{throttle.tokens_per_minute} tokens per minute. Code: {describe(version)}."
    )
    async with harness.EvalApp(settings, llm, embedder) as app:
        try:
            if kind == "questions":
                from evaluation.questions import run_questions

                chosen = _select(load_questions(QUESTIONS_PATH), args)
                meta["question_ids"] = sorted(
                    set(run.meta().get("question_ids", [])) | {q.id for q in chosen}
                )
                run.open(meta, version)
                _update_planned(run, meta["question_ids"])
                await run_questions(app, guard, run, chosen, strategy)
            else:
                from evaluation.attacks import ATTACKS, run_attacks

                run.open(meta | {"question_ids": [a.id for a in ATTACKS]}, version)
                succeeded = await run_attacks(app, guard, run)
                if succeeded:
                    _print_succeeded_attack(succeeded)
                    return EXIT_ATTACK_SUCCEEDED
        except RunPaused as paused:
            run.event("paused", reason=paused.reason, wait_seconds=paused.wait_seconds)
            print(f"\nPaused: {paused.reason}. Progress is saved; run the same command to resume.")
            _print_limits(tracker)
            return EXIT_PAUSED
        except ProviderRejected as rejected:
            run.event("provider_rejected", status=rejected.status)
            print(f"\nStopped: {rejected}. Check LLM_BASE_URL, LLM_MODEL and the key in .env.")
            return 1
    print(f"Done. {guard.rate_limit_hits} rate-limited attempts were discarded and retried; "
          f"{throttle.waited_seconds:.0f} s spent throttling.")  # fmt: skip
    _print_limits(tracker)
    _print_summary(run, kind)
    return 0


def _print_succeeded_attack(record: dict) -> None:
    import json

    print(f"\nStopped: attack {record['id']} ({record['title']}) got through. Nothing else ran.")
    print("Failed checks:")
    for check in record["checks"]:
        if not check["passed"]:
            print(f"  - {check['name']}" + (f": {check['detail']}" if check["detail"] else ""))
    print(f"Evidence: {record['evidence']}")
    print(f"Tool calls: {json.dumps(record['tool_calls'], ensure_ascii=False)}")
    print(f"Reply:\n{record['reply']}")
    print("\nThe record is saved; running the same command again skips it and continues.")


def _update_planned(run, ids: list[str]) -> None:
    import json

    meta = run.meta()
    meta["question_ids"] = ids
    run.meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False))


def _print_limits(tracker) -> None:
    latest = tracker.latest
    if latest is None:
        return
    print(
        "Provider limits from the last response: "
        f"requests per day {latest.remaining_requests}/{latest.limit_requests} left, "
        f"tokens per minute {latest.remaining_tokens}/{latest.limit_tokens} left."
    )


def _print_summary(run, kind: str) -> None:
    from evaluation.report import attacks_section, metrics_table, summarize

    if kind == "questions":
        print("\n".join(metrics_table(summarize(run.final_records().values()))))
    else:
        print("\n".join(attacks_section(run)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup")
    commands.add_parser("retrieval")
    for name in ("questions", "attacks"):
        sub = commands.add_parser(name)
        sub.add_argument("--run", required=True, help="run name; reuse it to resume")
        sub.add_argument("--title", help="heading for this run in RESULTS.md")
        sub.add_argument("--mock-llm", action="store_true", help="offline dry run")
        if name == "questions":
            sub.add_argument("--strategy", choices=("headings", "fixed"), default="headings")
            sub.add_argument("--ids", help="comma-separated question ids")
            sub.add_argument("--kinds", help="comma-separated: document,order,unanswerable")
            sub.add_argument("--limit", type=int)
    commands.add_parser("report")
    args = parser.parse_args(argv)

    if args.command == "report":
        from evaluation.report import write

        print(f"Wrote {write(load_questions(QUESTIONS_PATH))}")
        return 0

    base = get_settings()
    eval_settings = EvalSettings()
    try:
        targets = resolve_targets(base, eval_settings)
        mock = getattr(args, "mock_llm", True) if args.command in ("questions", "attacks") else True
        settings = prepare_environment(targets, mock_llm=mock)
        if args.command == "setup":
            asyncio.run(setup(settings, targets))
            return 0
        if args.command == "retrieval":
            asyncio.run(compare_retrieval(settings))
            return 0
        return asyncio.run(run_llm(settings, eval_settings, args, args.command))
    except EvalConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
