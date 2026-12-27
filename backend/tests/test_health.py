import uuid

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.services import readiness


async def test_health_returns_ok(client) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["x-request-id"]


async def test_health_echoes_request_id(client) -> None:
    response = await client.get("/health", headers={"X-Request-ID": "req-123"})
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "req-123"


@pytest.mark.parametrize("bad_id", ["has spaces <script>", "x" * 129, "semi;colon"])
async def test_invalid_request_id_is_replaced(client, bad_id: str) -> None:
    response = await client.get("/health", headers={"X-Request-ID": bad_id})
    assert response.status_code == 200
    returned = response.headers["x-request-id"]
    assert returned != bad_id
    uuid.UUID(returned)


async def test_ready_checks_database_and_redis(client) -> None:
    response = await client.get("/ready")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready"
    assert payload["checks"] == {"database": "ok", "redis": "ok"}


async def test_ready_returns_503_when_database_is_down(client, monkeypatch) -> None:
    async def database_down(_engine) -> bool:
        return False

    monkeypatch.setattr(readiness, "check_database", database_down)
    response = await client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "error", "redis": "ok"},
    }


async def test_ready_returns_503_when_redis_is_down(client, monkeypatch) -> None:
    async def redis_down(_url: str) -> bool:
        return False

    monkeypatch.setattr(readiness, "check_redis", redis_down)
    response = await client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "ok", "redis": "error"},
    }


async def test_check_redis_reports_unreachable_server() -> None:
    assert await readiness.check_redis("redis://127.0.0.1:1/0") is False


async def test_check_database_reports_unreachable_server() -> None:
    unreachable = create_async_engine("postgresql+psycopg://nobody:nothing@127.0.0.1:1/none")
    try:
        assert await readiness.check_database(unreachable) is False
    finally:
        await unreachable.dispose()
