"""Where an evaluation runs: its own database, Redis database and uploads folder.

``prepare_environment`` must run before anything imports app.db.session or app.main,
because the app builds its database engine from DATABASE_URL at import time.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine.url import make_url

from app.core.config import ROOT_DIR, Settings, get_settings

EVAL_DIR = ROOT_DIR / "eval"
QUESTIONS_PATH = EVAL_DIR / "questions.jsonl"
RUNS_DIR = EVAL_DIR / "runs"
DATA_DIR = EVAL_DIR / ".data"
RESULTS_PATH = ROOT_DIR / "docs" / "RESULTS.md"
EVAL_DB_SUFFIX = "_eval"
DEFAULT_EVAL_REDIS_DB = 14


class EvalConfigError(RuntimeError):
    pass


class EvalSettings(BaseSettings):
    """Evaluation-only settings, read from the same .env as the app."""

    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Blank: the dev database's server with "_eval" added to its name.
    eval_database_url: str | None = None
    # Blank: the dev Redis server, database 14.
    eval_redis_url: str | None = None
    # Provider limits to stay under. Defaults are Groq's free tier for openai/gpt-oss-120b.
    eval_requests_per_minute: int = Field(10, gt=0)
    eval_tokens_per_minute: int = Field(8000, gt=0)
    # A 429 asking to wait longer than this stops the run (progress is kept) instead.
    eval_max_wait_seconds: float = Field(180, gt=0)


@dataclass(frozen=True)
class EvalTargets:
    database_url: str
    redis_url: str
    upload_dir: Path

    @property
    def database_name(self) -> str:
        return make_url(self.database_url).database or ""


def _with_redis_db(url: str, db: int) -> str:
    base, _, _ = url.rpartition("/")
    return f"{base}/{db}" if base.startswith("redis") else url


def resolve_targets(settings: Settings, eval_settings: EvalSettings) -> EvalTargets:
    if eval_settings.eval_database_url:
        database_url = eval_settings.eval_database_url
    else:
        dev = make_url(settings.database_url)
        database_url = dev.set(database=f"{dev.database}{EVAL_DB_SUFFIX}").render_as_string(
            hide_password=False
        )
    redis_url = eval_settings.eval_redis_url or _with_redis_db(
        settings.redis_url, DEFAULT_EVAL_REDIS_DB
    )
    targets = EvalTargets(database_url, redis_url, DATA_DIR / "uploads")
    check_targets(targets, settings)
    return targets


def check_targets(targets: EvalTargets, settings: Settings) -> None:
    """Refuses anything that could touch dev or test data."""
    name = targets.database_name
    others = {make_url(settings.database_url).database}
    if settings.test_database_url:
        others.add(make_url(settings.test_database_url).database)
    if not name.endswith(EVAL_DB_SUFFIX) or name in others:
        raise EvalConfigError(
            f"Refusing to evaluate against database {name!r}: EVAL_DATABASE_URL must name a "
            f"separate database ending in {EVAL_DB_SUFFIX!r}"
        )
    shared = {
        settings.redis_url,
        settings.celery_broker_url,
        settings.celery_result_backend,
        settings.test_redis_url,
    }
    if targets.redis_url in shared:
        raise EvalConfigError(
            "Refusing to evaluate: EVAL_REDIS_URL must differ from REDIS_URL, the Celery URLs "
            "and TEST_REDIS_URL"
        )


def prepare_environment(targets: EvalTargets, *, mock_llm: bool) -> Settings:
    """Points the app at the evaluation targets and returns the settings it will use."""
    os.environ["DATABASE_URL"] = targets.database_url
    os.environ["REDIS_URL"] = targets.redis_url
    os.environ["UPLOAD_DIR"] = str(targets.upload_dir)
    os.environ["APP_ENV"] = "eval"
    os.environ["LOG_LEVEL"] = "WARNING"
    # One customer asks every question; the per-customer chat limit would stop the run.
    os.environ["CHAT_MAX_MESSAGES_PER_WINDOW"] = "1000000"
    os.environ["EMBEDDING_PROVIDER"] = "sentence-transformers"
    if mock_llm:
        os.environ["LLM_PROVIDER"] = "mock"
        os.environ["LLM_MOCK_TOKEN_DELAY_SECONDS"] = "0"
    get_settings.cache_clear()
    settings = get_settings()
    if not mock_llm and settings.llm_provider != "openai":
        raise EvalConfigError("Set LLM_PROVIDER=openai (and LLM_BASE_URL, LLM_MODEL) in .env")
    return settings
