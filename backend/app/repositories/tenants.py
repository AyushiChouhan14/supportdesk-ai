import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Tenant


async def get_by_slug(session: AsyncSession, slug: str) -> Tenant | None:
    return await session.scalar(select(Tenant).where(Tenant.slug == slug))


async def get_by_id(session: AsyncSession, tenant_id: uuid.UUID) -> Tenant | None:
    return await session.scalar(select(Tenant).where(Tenant.id == tenant_id))


async def get_by_widget_key(session: AsyncSession, widget_key: str) -> Tenant | None:
    return await session.scalar(select(Tenant).where(Tenant.widget_key == widget_key))


async def set_widget_origins(
    session: AsyncSession, tenant_id: uuid.UUID, origins: list[str]
) -> Tenant | None:
    return await session.scalar(
        update(Tenant)
        .where(Tenant.id == tenant_id)
        .values(widget_allowed_origins=origins)
        .returning(Tenant)
        .execution_options(populate_existing=True)
    )


async def create(session: AsyncSession, *, name: str, slug: str, widget_key: str) -> Tenant:
    tenant = Tenant(name=name, slug=slug, widget_key=widget_key)
    session.add(tenant)
    await session.flush()
    return tenant
