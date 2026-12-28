import os
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url

from app.core.config import get_settings

BACKEND_DIR = Path(__file__).resolve().parents[1]

_settings = get_settings()
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or _settings.test_database_url
if not TEST_DATABASE_URL:
    raise RuntimeError("TEST_DATABASE_URL must be set to run the test suite")

_test_db_name = make_url(TEST_DATABASE_URL).database or ""
_main_db_name = make_url(_settings.database_url).database or ""
if not _test_db_name.endswith("_test") or _test_db_name == _main_db_name:
    raise RuntimeError(
        f"Refusing to run tests against database {_test_db_name!r}: "
        "TEST_DATABASE_URL must point to a separate database whose name ends in '_test'"
    )

TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL") or _settings.test_redis_url
if not TEST_REDIS_URL:
    TEST_REDIS_URL = urlunsplit(urlsplit(_settings.redis_url)._replace(path="/15"))
_non_test_redis = {
    _settings.redis_url,
    _settings.celery_broker_url,
    _settings.celery_result_backend,
}
if TEST_REDIS_URL in _non_test_redis:
    raise RuntimeError(
        "Refusing to run tests: TEST_REDIS_URL must differ from REDIS_URL and the Celery URLs, "
        "because the suite flushes it"
    )

# App modules build the engine from DATABASE_URL at import time, so swap it first.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["REDIS_URL"] = TEST_REDIS_URL
os.environ["APP_ENV"] = "test"
# Tests never load the real model (CI doesn't install it) or write to the real uploads.
os.environ["EMBEDDING_PROVIDER"] = "fake"
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp(prefix="supportdesk-test-uploads-")
# Tests never call a real LLM; chat tests swap in scripted providers where they need to.
os.environ["LLM_PROVIDER"] = "mock"
os.environ["LLM_MOCK_TOKEN_DELAY_SECONDS"] = "0"
get_settings.cache_clear()

import httpx
import pytest
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_ingestion_enqueuer, get_suggestion_enqueuer
from app.core.redis import get_redis
from app.db.session import engine, get_db
from app.main import app


def _ensure_test_database(url: str) -> None:
    parsed = make_url(url)
    admin_engine = create_engine(
        parsed.set(database="postgres"), isolation_level="AUTOCOMMIT", pool_pre_ping=True
    )
    try:
        with admin_engine.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": parsed.database},
            ).scalar()
            if not exists:
                connection.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> Iterator[str]:
    _ensure_test_database(TEST_DATABASE_URL)
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.attributes["database_url"] = TEST_DATABASE_URL
    command.upgrade(alembic_cfg, "head")
    yield TEST_DATABASE_URL


@pytest.fixture(scope="session", autouse=True)
async def dispose_engine() -> AsyncIterator[None]:
    yield
    await engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def remove_test_uploads() -> Iterator[None]:
    yield
    shutil.rmtree(os.environ["UPLOAD_DIR"], ignore_errors=True)


@pytest.fixture()
async def db_session() -> AsyncIterator[AsyncSession]:
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        )
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest.fixture()
async def redis_client() -> AsyncIterator[Redis]:
    client = Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


@pytest.fixture()
def enqueued() -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Ingestion jobs the API asked for, as (tenant_id, document_id). Nothing reaches Celery."""
    return []


@pytest.fixture()
def suggestions_queued() -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Suggested replies the API asked for, as (tenant_id, ticket_id). Nothing reaches Celery."""
    return []


@pytest.fixture()
async def client(
    db_session: AsyncSession,
    redis_client: Redis,
    enqueued: list[tuple[uuid.UUID, uuid.UUID]],
    suggestions_queued: list[tuple[uuid.UUID, uuid.UUID]],
) -> AsyncIterator[httpx.AsyncClient]:
    async def override_get_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    def record(tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        enqueued.append((tenant_id, document_id))

    def record_suggestion(tenant_id: uuid.UUID, ticket_id: uuid.UUID) -> None:
        suggestions_queued.append((tenant_id, ticket_id))

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_redis] = lambda: redis_client
    app.dependency_overrides[get_ingestion_enqueuer] = lambda: record
    app.dependency_overrides[get_suggestion_enqueuer] = lambda: record_suggestion
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()
