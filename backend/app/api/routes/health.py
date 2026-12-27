from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.schemas.health import HealthResponse, ReadyResponse
from app.services import readiness

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get("/ready", response_model=ReadyResponse)
async def ready() -> JSONResponse:
    checks = await readiness.get_readiness()
    ready_ok = all(value == "ok" for value in checks.values())
    payload = ReadyResponse(status="ready" if ready_ok else "not_ready", checks=checks)
    return JSONResponse(status_code=200 if ready_ok else 503, content=payload.model_dump())
