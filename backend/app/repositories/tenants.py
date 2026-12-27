import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Tenant


async def get_by_slug(session: AsyncSession, slug: str) -> Tenant | None:
    return await session.scalar(select(Tenant).where(Tenant.slug == slug))


async def get_by_id(session: AsyncSession, tenant_id: uuid.UUID) -> Tenant | None:
    return await session.scalar(select(Tenant).where(Tenant.id == tenant_id))


async def create(session: AsyncSession, *, name: str, slug: str, widget_key: str) -> Tenant:
    tenant = Tenant(name=name, slug=slug, widget_key=widget_key)
    session.add(tenant)
    await session.flush()
    return tenant
