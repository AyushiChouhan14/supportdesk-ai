import re
from pathlib import Path

from app.core.config import Settings

ROOT = Path(__file__).resolve().parents[2]


def names_in(path: Path) -> set[str]:
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)=", path.read_text(), flags=re.MULTILINE))


def test_env_example_lists_every_setting() -> None:
    settings = {name.upper() for name in Settings.model_fields}
    assert sorted(settings - names_in(ROOT / ".env.example")) == []
