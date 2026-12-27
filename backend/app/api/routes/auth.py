from fastapi import APIRouter, Request, Response, status
from fastapi.responses import JSONResponse

from app.api.deps import AppSettings, CurrentUser, DbSession, RedisClient
from app.core.config import Settings
from app.core.errors import AuthenticationError
from app.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    RegisterTenantRequest,
    TokenResponse,
    UserOut,
)
from app.services import auth
from app.services.auth import IssuedSession

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_refresh_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        max_age=settings.refresh_token_ttl_seconds,
        path=settings.refresh_cookie_path,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite="strict",
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path=settings.refresh_cookie_path,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite="strict",
    )


def _session_response(
    response: Response, settings: Settings, issued: IssuedSession
) -> TokenResponse:
    _set_refresh_cookie(response, settings, issued.refresh_token)
    response.headers["Cache-Control"] = "no-store"
    return issued.body


@router.post("/register-tenant", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register_tenant(
    body: RegisterTenantRequest, response: Response, session: DbSession, settings: AppSettings
) -> TokenResponse:
    issued = await auth.register_tenant(session, settings, body)
    return _session_response(response, settings, issued)


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest, response: Response, session: DbSession, settings: AppSettings
) -> TokenResponse:
    issued = await auth.register_customer(session, settings, body)
    return _session_response(response, settings, issued)


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: DbSession,
    redis: RedisClient,
    settings: AppSettings,
) -> TokenResponse:
    client_ip = request.client.host if request.client else "unknown"
    issued = await auth.login(session, redis, settings, body, client_ip=client_ip)
    return _session_response(response, settings, issued)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    request: Request, response: Response, session: DbSession, settings: AppSettings
) -> TokenResponse | JSONResponse:
    try:
        issued = await auth.refresh(
            session, settings, request.cookies.get(settings.refresh_cookie_name)
        )
    except AuthenticationError as exc:
        failure = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        _clear_refresh_cookie(failure, settings)
        return failure
    return _session_response(response, settings, issued)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, session: DbSession, settings: AppSettings) -> Response:
    await auth.logout(session, request.cookies.get(settings.refresh_cookie_name))
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)
    return response


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser, session: DbSession) -> UserOut:
    return await auth.get_profile(session, user)
