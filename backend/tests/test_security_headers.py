import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse

from app import main
from app.core.config import get_settings
from app.core.middleware import RequestIdMiddleware, SecurityHeadersMiddleware

EXPECTED = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
}


def assert_secured(response: httpx.Response) -> None:
    for name, value in EXPECTED.items():
        assert response.headers.get(name) == value, name
    assert response.headers["strict-transport-security"].startswith("max-age=")
    assert response.headers["cache-control"] == "no-store"


async def test_api_responses_carry_security_headers(client) -> None:
    for response in (
        await client.get("/health"),
        await client.get("/auth/me"),  # 401
        await client.get("/no-such-route"),  # 404
    ):
        assert_secured(response)
        assert response.headers.get_list("x-content-type-options") == ["nosniff"]


def small_app(*, docs_enabled: bool = False) -> FastAPI:
    app = FastAPI()

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("unhandled")

    @app.get("/cached")
    async def cached() -> JSONResponse:
        return JSONResponse({}, headers={"Cache-Control": "public, max-age=60"})

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        async def chunks():
            yield b"data: one\n\n"
            yield b"data: two\n\n"

        return StreamingResponse(chunks(), media_type="text/event-stream")

    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, docs_enabled=docs_enabled)
    return app


def client_for(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_unhandled_errors_and_streams_are_covered_too() -> None:
    async with client_for(small_app()) as client:
        error = await client.get("/boom")
        assert error.status_code == 500
        assert_secured(error)

        async with client.stream("GET", "/stream") as stream:
            assert_secured(stream)
            body = b"".join([chunk async for chunk in stream.aiter_bytes()])
        assert body == b"data: one\n\ndata: two\n\n"


async def test_a_route_that_sets_its_own_cache_policy_keeps_it() -> None:
    async with client_for(small_app()) as client:
        response = await client.get("/cached")
    assert response.headers.get_list("cache-control") == ["public, max-age=60"]


async def test_docs_get_a_looser_policy_only_where_they_are_served() -> None:
    async with client_for(small_app(docs_enabled=True)) as client:
        docs = await client.get("/docs")
        api = await client.get("/cached")
    assert docs.status_code == 200
    assert "content-security-policy" not in docs.headers
    assert docs.headers["x-frame-options"] == "DENY"
    assert api.headers["content-security-policy"] == EXPECTED["content-security-policy"]

    async with client_for(small_app(docs_enabled=False)) as client:
        hidden = await client.get("/docs")
    assert hidden.headers["content-security-policy"] == EXPECTED["content-security-policy"]


async def test_production_serves_no_api_docs(monkeypatch) -> None:
    production = get_settings().model_copy(update={"app_env": "production"})
    monkeypatch.setattr(main, "get_settings", lambda: production)
    async with client_for(main.create_app()) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            response = await client.get(path)
            assert response.status_code == 404, path
            assert_secured(response)


async def test_development_still_serves_api_docs(monkeypatch) -> None:
    development = get_settings().model_copy(update={"app_env": "development"})
    monkeypatch.setattr(main, "get_settings", lambda: development)
    async with client_for(main.create_app()) as client:
        assert (await client.get("/openapi.json")).status_code == 200
