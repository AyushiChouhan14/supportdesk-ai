from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, text

import app.models  # noqa: F401
from app.db.base import Base


async def test_tests_run_against_separate_test_database(db_session) -> None:
    name = await db_session.scalar(text("SELECT current_database()"))
    assert name.endswith("_test")


async def test_pgvector_extension_is_installed(db_session) -> None:
    extension = await db_session.scalar(
        text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
    )
    assert extension == "vector"


def test_models_match_migrations(migrated_database: str) -> None:
    engine = create_engine(migrated_database)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            diff = compare_metadata(context, Base.metadata)
    finally:
        engine.dispose()
    assert diff == []
