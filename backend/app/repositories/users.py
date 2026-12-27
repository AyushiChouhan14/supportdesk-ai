import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import Role
from app.models import User


async def get_by_id(session: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID) -> User | None:
    return await session.scalar(select(User).where(User.tenant_id == tenant_id, User.id == user_id))


async def get_by_email(session: AsyncSession, tenant_id: uuid.UUID, email: str) -> User | None:
    return await session.scalar(
        select(User).where(User.tenant_id == tenant_id, User.email == email.lower())
    )


async def create(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    email: str,
    password_hash: str,
    role: Role,
) -> User:
    user = User(
        tenant_id=tenant_id, email=email.lower(), password_hash=password_hash, role=role.value
    )
    session.add(user)
    await session.flush()
    return user


async def list_by_role(session: AsyncSession, tenant_id: uuid.UUID, role: Role) -> Sequence[User]:
    result = await session.scalars(
        select(User)
        .where(User.tenant_id == tenant_id, User.role == role.value)
        .order_by(User.created_at, User.email)
    )
    return result.all()
