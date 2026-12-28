"""Which code produced a run: the git commit, plus a fingerprint of uncommitted changes so
two sessions on the same commit but different working trees can be told apart."""

import hashlib
import subprocess
from pathlib import Path
from typing import Any

from evaluation.config import ROOT_DIR

# Outputs of the evaluation itself; they change on every run and are not code.
OUTPUT_PATHS = ("eval/runs", "eval/.data", "docs/RESULTS.md")


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, check=True, timeout=30
    ).stdout


def code_version(root: Path = ROOT_DIR) -> dict[str, Any]:
    try:
        commit = _git(root, "rev-parse", "HEAD").decode().strip()
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": None, "fingerprint": None}
    excludes = [f":(exclude){path}" for path in OUTPUT_PATHS]
    diff = _git(root, "diff", "HEAD", "--binary", "--", ".", *excludes)
    untracked = _untracked(root, excludes)
    if not diff and not untracked:
        return {"commit": commit, "dirty": False, "fingerprint": None}
    digest = hashlib.sha256(diff)
    for name in untracked:
        digest.update(name.encode() + b"\0")
        file = root / name
        if file.is_file():
            digest.update(file.read_bytes())
    return {"commit": commit, "dirty": True, "fingerprint": digest.hexdigest()[:12]}


def _untracked(root: Path, excludes: list[str]) -> list[str]:
    out = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".", *excludes)
    return sorted(name for name in out.decode().split("\0") if name)


def describe(version: dict[str, Any]) -> str:
    commit = version.get("commit")
    if not commit:
        return "unknown (not a git checkout)"
    text = f"commit `{commit[:7]}`"
    if version.get("dirty"):
        text += f" plus uncommitted changes (fingerprint `{version['fingerprint']}`)"
    return text
