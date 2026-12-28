"""The embeddable widget: public config, guest sessions and the admin's settings."""

import logging
import uuid

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import NotFoundError
from app.core.security import create_guest_token
from app.models import User
from app.repositories import tenants
from app.schemas.widget import GuestSessionOut, WidgetConfigOut, WidgetSettingsOut
from app.services.widget_limits import check_session_allowed

logger = logging.getLogger(__name__)

# Same answer for a key that never existed and one from a deleted store.
UNKNOWN_WIDGET = "This chat widget isn't available"


async def get_config(session: AsyncSession, widget_key: str) -> WidgetConfigOut:
    tenant = await tenants.get_by_widget_key(session, widget_key)
    if tenant is None:
        raise NotFoundError(UNKNOWN_WIDGET)
    return WidgetConfigOut(
        store_name=tenant.name,
        tenant_slug=tenant.slug,
        allowed_origins=list(tenant.widget_allowed_origins),
    )


async def start_session(
    session: AsyncSession, redis: Redis, settings: Settings, *, widget_key: str, client_ip: str
) -> GuestSessionOut:
    """A guest token for the store that owns ``widget_key``. The key is public, so this is
    limited per IP; what a guest can do with the token is limited further per message."""
    await check_session_allowed(redis, settings, client_ip=client_ip)
    tenant = await tenants.get_by_widget_key(session, widget_key)
    if tenant is None:
        raise NotFoundError(UNKNOWN_WIDGET)
    guest_id = uuid.uuid4()
    logger.info(
        "guest session started", extra={"tenant_id": str(tenant.id), "guest_id": str(guest_id)}
    )
    return GuestSessionOut(
        token=create_guest_token(guest_id=guest_id, tenant_id=tenant.id),
        expires_in=settings.widget_session_ttl_seconds,
        store_name=tenant.name,
        tenant_slug=tenant.slug,
    )


async def get_settings(session: AsyncSession, admin: User) -> WidgetSettingsOut:
    tenant = await tenants.get_by_id(session, admin.tenant_id)
    if tenant is None:
        raise NotFoundError()
    return WidgetSettingsOut(
        widget_key=tenant.widget_key, allowed_origins=list(tenant.widget_allowed_origins)
    )


async def update_origins(
    session: AsyncSession, admin: User, origins: list[str]
) -> WidgetSettingsOut:
    """``origins`` is already normalized by the request schema."""
    tenant = await tenants.set_widget_origins(session, admin.tenant_id, origins)
    if tenant is None:
        raise NotFoundError()
    await session.commit()
    logger.info(
        "widget origins updated",
        extra={"tenant_id": str(admin.tenant_id), "user_id": str(admin.id), "count": len(origins)},
    )
    return WidgetSettingsOut(
        widget_key=tenant.widget_key, allowed_origins=list(tenant.widget_allowed_origins)
    )
