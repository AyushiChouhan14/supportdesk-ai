import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AuthenticationError, ConflictError, NotFoundError, PermissionDeniedError
from app.core.roles import Role
from app.core.security import (
    create_access_token,
    hash_password_async,
    hash_refresh_token,
    new_refresh_token,
    parse_refresh_token,
    password_needs_rehash,
    verify_dummy_password_async,
    verify_password_async,
)
from app.models import Tenant, User
from app.repositories import refresh_tokens, tenants, users
from app.schemas.auth import (
    CreateAgentRequest,
    LoginRequest,
    RegisterRequest,
    RegisterTenantRequest,
    TenantOut,
    TokenResponse,
    UserOut,
)
from app.services import rate_limit

INVALID_CREDENTIALS = "Invalid tenant, email or password"
INVALID_SESSION = "Your session has ended. Please sign in again."
DEMO_NO_NEW_ACCOUNTS = (
    "This is a demo, so new accounts are turned off. Sign in with one of the demo accounts."
)


@dataclass(frozen=True)
class IssuedSession:
    body: TokenResponse
    refresh_token: str


def _utcnow() -> datetime:
    return datetime.now(UTC)


def user_out(user: User, tenant: Tenant) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        role=Role(user.role),
        tenant=TenantOut(id=tenant.id, name=tenant.name, slug=tenant.slug),
    )


async def _issue_session(
    session: AsyncSession,
    settings: Settings,
    *,
    tenant: Tenant,
    user: User,
    family_id: uuid.UUID | None = None,
) -> tuple[IssuedSession, uuid.UUID]:
    raw_refresh = new_refresh_token(tenant.id)
    stored = await refresh_tokens.create(
        session,
        tenant_id=tenant.id,
        user_id=user.id,
        token_hash=hash_refresh_token(raw_refresh),
        family_id=family_id or uuid.uuid4(),
        expires_at=_utcnow() + timedelta(seconds=settings.refresh_token_ttl_seconds),
    )
    access = create_access_token(user_id=user.id, tenant_id=tenant.id, role=user.role)
    body = TokenResponse(
        access_token=access,
        expires_in=settings.access_token_ttl_seconds,
        user=user_out(user, tenant),
    )
    return IssuedSession(body=body, refresh_token=raw_refresh), stored.id


async def register_tenant(
    session: AsyncSession, settings: Settings, data: RegisterTenantRequest
) -> IssuedSession:
    if settings.demo_mode:
        raise PermissionDeniedError(DEMO_NO_NEW_ACCOUNTS)
    if not settings.tenant_signup_enabled:
        raise PermissionDeniedError("New store sign-up is disabled")
    if await tenants.get_by_slug(session, data.tenant_slug) is not None:
        raise ConflictError("That store URL is already taken")
    try:
        tenant = await tenants.create(
            session,
            name=data.tenant_name,
            slug=data.tenant_slug,
            widget_key=secrets.token_urlsafe(24),
        )
        admin = await users.create(
            session,
            tenant_id=tenant.id,
            email=data.email,
            password_hash=await hash_password_async(data.password),
            role=Role.ADMIN,
        )
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("That store URL is already taken") from exc
    issued, _ = await _issue_session(session, settings, tenant=tenant, user=admin)
    await session.commit()
    return issued


async def _create_user(
    session: AsyncSession, *, tenant_id: uuid.UUID, email: str, password: str, role: Role
) -> User:
    if await users.get_by_email(session, tenant_id, email) is not None:
        raise ConflictError("An account with this email already exists")
    try:
        return await users.create(
            session,
            tenant_id=tenant_id,
            email=email,
            password_hash=await hash_password_async(password),
            role=role,
        )
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("An account with this email already exists") from exc


async def register_customer(
    session: AsyncSession, settings: Settings, data: RegisterRequest
) -> IssuedSession:
    if settings.demo_mode:
        raise PermissionDeniedError(DEMO_NO_NEW_ACCOUNTS)
    tenant = await tenants.get_by_slug(session, data.tenant_slug)
    if tenant is None:
        raise NotFoundError("Store not found")
    customer = await _create_user(
        session, tenant_id=tenant.id, email=data.email, password=data.password, role=Role.CUSTOMER
    )
    issued, _ = await _issue_session(session, settings, tenant=tenant, user=customer)
    await session.commit()
    return issued


async def login(
    session: AsyncSession,
    redis: Redis,
    settings: Settings,
    data: LoginRequest,
    *,
    client_ip: str,
) -> IssuedSession:
    limiter_args = {"tenant_slug": data.tenant_slug, "email": data.email}
    await rate_limit.check_login_allowed(redis, settings, client_ip=client_ip, **limiter_args)
    finished = False
    try:
        tenant = await tenants.get_by_slug(session, data.tenant_slug)
        user = await users.get_by_email(session, tenant.id, data.email) if tenant else None
        if tenant is None or user is None:
            await verify_dummy_password_async(data.password)
            await rate_limit.record_login_failure(redis, settings, **limiter_args)
            finished = True
            raise AuthenticationError(INVALID_CREDENTIALS)
        if not await verify_password_async(data.password, user.password_hash):
            await rate_limit.record_login_failure(redis, settings, **limiter_args)
            finished = True
            raise AuthenticationError(INVALID_CREDENTIALS)

        await rate_limit.clear_login_failures(redis, **limiter_args)
        finished = True
        if password_needs_rehash(user.password_hash):
            user.password_hash = await hash_password_async(data.password)
        issued, _ = await _issue_session(session, settings, tenant=tenant, user=user)
        await session.commit()
        return issued
    finally:
        if not finished:
            await rate_limit.release_login_slot(redis, **limiter_args)


async def refresh(
    session: AsyncSession, settings: Settings, raw_token: str | None
) -> IssuedSession:
    tenant_id = parse_refresh_token(raw_token) if raw_token else None
    if tenant_id is None:
        raise AuthenticationError(INVALID_SESSION)
    stored = await refresh_tokens.get_by_hash_for_update(
        session, tenant_id, hash_refresh_token(raw_token or "")
    )
    if stored is None:
        raise AuthenticationError(INVALID_SESSION)

    now = _utcnow()
    if stored.revoked_at is not None:
        # A rotated token was presented again: assume it was stolen and end the whole session.
        await refresh_tokens.revoke_family(session, tenant_id, stored.family_id, now)
        await session.commit()
        raise AuthenticationError(INVALID_SESSION)
    if stored.expires_at <= now:
        stored.revoked_at = now
        await session.commit()
        raise AuthenticationError(INVALID_SESSION)

    tenant = await tenants.get_by_id(session, tenant_id)
    user = await users.get_by_id(session, tenant_id, stored.user_id)
    if tenant is None or user is None:
        raise AuthenticationError(INVALID_SESSION)

    issued, new_id = await _issue_session(
        session, settings, tenant=tenant, user=user, family_id=stored.family_id
    )
    stored.revoked_at = now
    stored.replaced_by_id = new_id
    await session.commit()
    return issued


async def logout(session: AsyncSession, raw_token: str | None) -> None:
    tenant_id = parse_refresh_token(raw_token) if raw_token else None
    if tenant_id is None:
        return
    stored = await refresh_tokens.get_by_hash_for_update(
        session, tenant_id, hash_refresh_token(raw_token or "")
    )
    if stored is None:
        return
    await refresh_tokens.revoke_family(session, tenant_id, stored.family_id, _utcnow())
    await session.commit()


async def get_profile(session: AsyncSession, user: User) -> UserOut:
    tenant = await tenants.get_by_id(session, user.tenant_id)
    if tenant is None:
        raise AuthenticationError()
    return user_out(user, tenant)


async def create_agent(
    session: AsyncSession, settings: Settings, admin: User, data: CreateAgentRequest
) -> User:
    if admin.role != Role.ADMIN:
        raise PermissionDeniedError()
    if settings.demo_mode:
        raise PermissionDeniedError(DEMO_NO_NEW_ACCOUNTS)
    agent = await _create_user(
        session,
        tenant_id=admin.tenant_id,
        email=data.email,
        password=data.password,
        role=Role.AGENT,
    )
    await session.commit()
    return agent


async def list_agents(session: AsyncSession, admin: User) -> Sequence[User]:
    if admin.role != Role.ADMIN:
        raise PermissionDeniedError()
    return await users.list_by_role(session, admin.tenant_id, Role.AGENT)
