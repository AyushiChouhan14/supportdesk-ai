import logging

import httpx

from app.main import create_app


async def test_unhandled_error_returns_json_500_with_request_id(caplog) -> None:
    app = create_app()

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("internal detail that must not leak")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with caplog.at_level(logging.ERROR, logger="app.request"):
            response = await client.get("/boom", headers={"X-Request-ID": "err-1"})

    assert response.status_code == 500
    assert response.headers["x-request-id"] == "err-1"
    assert response.json() == {"detail": "Internal server error", "request_id": "err-1"}
    assert "internal detail" not in response.text

    error_records = [r for r in caplog.records if r.getMessage() == "unhandled error"]
    assert len(error_records) == 1
    assert error_records[0].request_id == "err-1"
