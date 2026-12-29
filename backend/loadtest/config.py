"""Load-test targets. Refuses the dev, test and evaluation databases."""

import os
from dataclasses import dataclass
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine.url import make_url

from app.core.config import ROOT_DIR, Settings, get_settings

LOAD_DB_SUFFIX = "_load"
DEFAULT_LOAD_REDIS_DB = 13
DATA_DIR = ROOT_DIR / "loadtest" / ".data"
RESULTS_PATH = ROOT_DIR / "docs" / "LOADTEST.md"


class LoadConfigError(RuntimeError):
    pass


class LoadSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    load_database_url: str | None = None
    load_redis_url: str | None = None


@dataclass(frozen=True)
class LoadTargets:
    database_url: str
    redis_url: str
    upload_dir: Path

    @property
    def database_name(self) -> str:
        return make_url(self.database_url).database or ""


def _with_redis_db(url: str, db: int) -> str:
    base, _, _ = url.rpartition("/")
    return f"{base}/{db}" if base.startswith("redis") else url


def resolve_targets(settings: Settings, load_settings: LoadSettings) -> LoadTargets:
    if load_settings.load_database_url:
        database_url = load_settings.load_database_url
    else:
        dev = make_url(settings.database_url)
        database_url = dev.set(database=f"{dev.database}{LOAD_DB_SUFFIX}").render_as_string(
            hide_password=False
        )
    redis_url = load_settings.load_redis_url or _with_redis_db(
        settings.redis_url, DEFAULT_LOAD_REDIS_DB
    )
    targets = LoadTargets(database_url, redis_url, DATA_DIR / "uploads")
    check_targets(targets, settings)
    return targets


def check_targets(targets: LoadTargets, settings: Settings) -> None:
    name = targets.database_name
    others = {make_url(settings.database_url).database}
    if settings.test_database_url:
        others.add(make_url(settings.test_database_url).database)
    eval_name = f"{make_url(settings.database_url).database}_eval"
    others.add(eval_name)
    if not name.endswith(LOAD_DB_SUFFIX) or name in others:
        raise LoadConfigError(
            f"Refusing to load-test against database {name!r}: LOAD_DATABASE_URL must name a "
            f"separate database ending in {LOAD_DB_SUFFIX!r}"
        )
    shared = {
        settings.redis_url,
        settings.celery_broker_url,
        settings.celery_result_backend,
        settings.test_redis_url,
        _with_redis_db(settings.redis_url, 14),
    }
    if targets.redis_url in shared:
        raise LoadConfigError(
            "Refusing to load-test: LOAD_REDIS_URL must differ from REDIS_URL, the Celery URLs, "
            "TEST_REDIS_URL and the evaluation Redis database"
        )


def prepare_environment(targets: LoadTargets) -> Settings:
    """Point the process at the load-test database. Call before importing the app engine."""
    os.environ["DATABASE_URL"] = targets.database_url
    os.environ["REDIS_URL"] = targets.redis_url
    os.environ["CELERY_BROKER_URL"] = targets.redis_url
    os.environ["CELERY_RESULT_BACKEND"] = targets.redis_url
    os.environ["UPLOAD_DIR"] = str(targets.upload_dir)
    os.environ["APP_ENV"] = "development"
    os.environ["LLM_PROVIDER"] = "mock"
    os.environ["LLM_MOCK_TOKEN_DELAY_SECONDS"] = "0"
    os.environ["EMBEDDING_PROVIDER"] = "sentence-transformers"
    os.environ["LOG_LEVEL"] = "WARNING"
    get_settings.cache_clear()
    return get_settings()
