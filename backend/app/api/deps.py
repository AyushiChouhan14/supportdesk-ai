from collections.abc import Awaitable, Callable
from functools import partial
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import AuthenticationError, PermissionDeniedError
from app.core.redis import get_redis
from app.core.roles import Role
from app.core.security import InvalidTokenError, decode_access_token
from app.core.storage import LocalFileStorage, get_storage
from app.db.session import SessionLocal, get_db
from app.llm.client import LlmClient, get_llm_client
from app.llm.embeddings import get_embedder
from app.models import User
from app.repositories import users
from app.services.chat import EmbedderFactory
from app.services.documents import Enqueue
from app.services.ingestion import SessionFactory
from app.services.ticket_intake import SuggestionEnqueue

DbSession = Annotated[AsyncSession, Depends(get_db)]
RedisClient = Annotated[Redis, Depends(get_redis)]
AppSettings = Annotated[Settings, Depends(get_settings)]

_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    session: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    if credentials is None:
        raise AuthenticationError()
    try:
        claims = decode_access_token(credentials.credentials)
    except InvalidTokenError as exc:
        raise AuthenticationError(
            "Access token expired" if exc.reason == "expired" else "Invalid access token"
        ) from exc
    # The role is re-read from the database so a demoted user loses access immediately.
    user = await users.get_by_id(session, claims.tenant_id, claims.user_id)
    if user is None:
        raise AuthenticationError("Invalid access token")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*roles: Role) -> Callable[[User], Awaitable[User]]:
    allowed = {role.value for role in roles}

    async def dependency(user: CurrentUser) -> User:
        if user.role not in allowed:
            raise PermissionDeniedError()
        return user

    return dependency


def get_document_storage(settings: AppSettings) -> LocalFileStorage:
    return get_storage(settings)


def get_session_factory() -> SessionFactory:
    return SessionLocal


def get_embedder_factory(settings: AppSettings) -> EmbedderFactory:
    # Called in a worker thread on first use: loading the model takes a few seconds.
    return partial(get_embedder, settings)


def get_llm(settings: AppSettings) -> LlmClient:
    return get_llm_client(settings)


def get_ingestion_enqueuer() -> Enqueue:
    from app.workers.tasks import enqueue_ingestion

    return enqueue_ingestion


def get_suggestion_enqueuer() -> SuggestionEnqueue:
    from app.workers.tasks import enqueue_suggestion

    return enqueue_suggestion


DocumentStorage = Annotated[LocalFileStorage, Depends(get_document_storage)]
IngestionEnqueuer = Annotated[Enqueue, Depends(get_ingestion_enqueuer)]
SuggestionEnqueuer = Annotated[SuggestionEnqueue, Depends(get_suggestion_enqueuer)]
SessionFactoryDep = Annotated[SessionFactory, Depends(get_session_factory)]
EmbedderFactoryDep = Annotated[EmbedderFactory, Depends(get_embedder_factory)]
Llm = Annotated[LlmClient, Depends(get_llm)]

CustomerUser = Annotated[User, Depends(require_roles(Role.CUSTOMER))]
AgentUser = Annotated[User, Depends(require_roles(Role.AGENT, Role.ADMIN))]
AdminUser = Annotated[User, Depends(require_roles(Role.ADMIN))]
