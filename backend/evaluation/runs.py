"""Run folders: metadata plus one JSON line per finished item, so a run can stop at any
point (a long rate-limit wait, Ctrl+C) and resume where it left off."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evaluation.config import RUNS_DIR


class RunMismatchError(RuntimeError):
    pass


# Changing any of these mid-run would mix two different evaluations in one result.
PINNED_KEYS = ("kind", "model", "provider_host", "strategy", "dataset_hash", "mock_llm")


@dataclass(frozen=True)
class RunFolder:
    path: Path
    # Session number and code version of this sitting, copied onto every record it appends.
    stamp: dict[str, Any] = field(default_factory=dict, compare=False)

    @classmethod
    def named(cls, name: str, root: Path = RUNS_DIR) -> "RunFolder":
        if not name.replace("-", "").replace("_", "").isalnum():
            raise ValueError("Run names may only use letters, digits, - and _")
        return cls(root / name)

    @property
    def meta_path(self) -> Path:
        return self.path / "meta.json"

    @property
    def records_path(self) -> Path:
        return self.path / "records.jsonl"

    @property
    def events_path(self) -> Path:
        return self.path / "events.jsonl"

    def meta(self) -> dict[str, Any]:
        return json.loads(self.meta_path.read_text()) if self.meta_path.exists() else {}

    def open(self, meta: dict[str, Any], version: dict[str, Any] | None = None) -> dict[str, Any]:
        """Starts the run, or checks a resumed one was started with the same settings.
        Each call is a session: its start time, model and code version are kept in meta."""
        existing = self.meta()
        if existing:
            changed = [k for k in PINNED_KEYS if existing.get(k) != meta.get(k)]
            if changed:
                raise RunMismatchError(
                    f"Run {self.path.name!r} was started with different {', '.join(changed)}. "
                    "Use a new --run name."
                )
            meta = existing
        else:
            self.path.mkdir(parents=True, exist_ok=True)
            meta = meta | {"started_at": now_iso()}
        sessions = meta.setdefault("sessions", [])
        session = {"session": len(sessions) + 1, "started_at": now_iso(),
                   "model": meta.get("model"), **(version or {})}  # fmt: skip
        sessions.append(session)
        self.meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False))
        self.stamp.clear()
        self.stamp.update({k: session.get(k) for k in ("session", "commit", "fingerprint")})
        return meta

    def code_versions(self) -> list[dict[str, Any]]:
        """Distinct code versions across the sessions that produced at least one record."""
        used = {r.get("session") for r in self.records()}
        seen: dict[tuple, dict[str, Any]] = {}
        for s in self.meta().get("sessions", []):
            if s["session"] in used:
                seen.setdefault((s.get("commit"), s.get("fingerprint")), s)
        return list(seen.values())

    def records(self) -> list[dict[str, Any]]:
        if not self.records_path.exists():
            return []
        lines = self.records_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def final_records(self) -> dict[str, dict[str, Any]]:
        """The latest record per item id. Provider errors are kept but retried on resume."""
        latest: dict[str, dict[str, Any]] = {}
        for record in self.records():
            latest[record["id"]] = record
        return latest

    def done_ids(self) -> set[str]:
        return {i for i, r in self.final_records().items() if r.get("status") == "ok"}

    def append(self, record: dict[str, Any]) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        with self.records_path.open("a", encoding="utf-8") as handle:
            line = record | self.stamp | {"finished_at": now_iso()}
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")

    def event(self, kind: str, **details: Any) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        with self.events_path.open("a", encoding="utf-8") as handle:
            line = {"at": now_iso(), "event": kind, **details}
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")

    def events(self) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        lines = self.events_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
