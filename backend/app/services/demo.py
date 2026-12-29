"""Nightly reset of a public demo (DEMO_MODE): whatever visitors changed is thrown away and
the seeded stores, accounts, catalogue, orders and policies are put back.

The seeded stores' rows are kept, with the same ids and widget keys, so store sites that
embed the widget keep working. Everything that belongs to them is deleted and seeded
again, and any other store is deleted. It is one transaction: a failed reset changes
nothing. Refuses to run unless DEMO_MODE is on.
"""

import logging
from dataclasses import dataclass

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.roles import Role
from app.core.storage import Storage
from app.db.base import Base
from app.db.seed import CUSTOMER_LOCAL_PARTS, TENANTS, seed
from app.models import Document, Tenant
from app.schemas.public import DemoAccountOut, PublicConfigOut
from app.services.documents import Enqueue

logger = logging.getLogger(__name__)

# Two resets at once (a slow one and the next schedule) would fight over the same rows.
RESET_LOCK_ID = 0x5D_DE_40


class DemoResetRefusedError(RuntimeError):
    pass


def public_config(settings: Settings) -> PublicConfigOut:
    """In demo mode the seeded logins are public on purpose: visitors can't make their own.
    The password is SEED_DEMO_PASSWORD, so it must not be reused anywhere else."""
    if not settings.demo_mode:
        return PublicConfigOut(
            demo_mode=False, store_signup=settings.tenant_signup_enabled, customer_signup=True
        )
    password = settings.seed_demo_password
    # The first seeded account of each role (app/db/seed.py).
    local_parts = {Role.CUSTOMER: CUSTOMER_LOCAL_PARTS[0], Role.AGENT: "agent", Role.ADMIN: "admin"}
    return PublicConfigOut(
        demo_mode=True,
        store_signup=False,
        customer_signup=False,
        demo_accounts=[
            DemoAccountOut(
                store_name=spec.name,
                store_slug=spec.slug,
                email=f"{local}@{spec.email_domain}",
                role=role,
            )
            for spec in TENANTS
            for role, local in local_parts.items()
        ],
        demo_password=password.get_secret_value() if password else None,
    )


@dataclass(frozen=True)
class ResetResult:
    stores_removed: int
    files_removed: int


async def reset_demo_data(
    session: AsyncSession, settings: Settings, storage: Storage, enqueue: Enqueue | None = None
) -> ResetResult | None:
    """Returns None if another reset holds the lock."""
    if not settings.demo_mode:
        raise DemoResetRefusedError("DEMO_MODE is off: refusing to delete data")
    if not await session.scalar(select(func.pg_try_advisory_xact_lock(RESET_LOCK_ID))):
        logger.warning("demo reset already running")
        return None

    old_files = list(await session.scalars(select(Document.storage_key)))
    tenant_owned = [table for table in Base.metadata.sorted_tables if table.name != "tenants"]
    # No CASCADE: if a table ever pointed at something not listed here, this fails loudly
    # instead of quietly emptying it.
    quote = session.get_bind().dialect.identifier_preparer.quote
    names = ", ".join(quote(table.name) for table in tenant_owned)
    await session.execute(text(f"TRUNCATE {names}"))
    seeded = [spec.slug for spec in TENANTS]
    removed = await session.execute(delete(Tenant).where(Tenant.slug.not_in(seeded)))
    # The seed adds the demo origins back; anything a visitor added goes.
    await session.execute(update(Tenant).values(widget_allowed_origins=[]))
    # Commits the truncation, the deletions and the fresh demo data together.
    await seed(session, settings, storage=storage, enqueue=enqueue)

    files_removed = 0
    for key in old_files:
        try:
            storage.delete(key)
            files_removed += 1
        except OSError as exc:
            logger.warning(
                "demo reset could not delete a file",
                extra={"storage_key": key, "error_type": type(exc).__name__},
            )
    result = ResetResult(stores_removed=removed.rowcount or 0, files_removed=files_removed)
    logger.info(
        "demo data reset",
        extra={"stores_removed": result.stores_removed, "files_removed": files_removed},
    )
    return result
