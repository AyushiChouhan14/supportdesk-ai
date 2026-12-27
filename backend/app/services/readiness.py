import asyncio
import logging

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import get_settings
from app.db.session import engine

logger = logging.getLogger("app.readiness")

CHECK_TIMEOUT_SECONDS = 3.0


async def check_database(db_engine: AsyncEngine) -> bool:
    async def ping() -> None:
        async with db_engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(ping(), timeout=CHECK_TIMEOUT_SECONDS)
        return True
    except Exception as exc:
        logger.warning("database readiness check failed", extra={"error": type(exc).__name__})
        return False


async def check_redis(redis_url: str) -> bool:
    client = Redis.from_url(redis_url, socket_connect_timeout=CHECK_TIMEOUT_SECONDS)
    try:
        await asyncio.wait_for(client.ping(), timeout=CHECK_TIMEOUT_SECONDS)
        return True
    except Exception as exc:
        logger.warning("redis readiness check failed", extra={"error": type(exc).__name__})
        return False
    finally:
        await client.aclose()


async def get_readiness() -> dict[str, str]:
    database_ok, redis_ok = await asyncio.gather(
        check_database(engine), check_redis(get_settings().redis_url)
    )
    return {
        "database": "ok" if database_ok else "error",
        "redis": "ok" if redis_ok else "error",
    }
