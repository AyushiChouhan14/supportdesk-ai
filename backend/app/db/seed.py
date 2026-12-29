import asyncio
import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import Settings, get_settings
from app.core.documents import DocumentKind, DocumentStatus
from app.core.order_status import FULFILMENT_STEPS, OrderStatus
from app.core.roles import Role
from app.core.security import hash_password
from app.core.storage import Storage, get_storage
from app.models import Document, Order, OrderItem, Product, ProductVariant, Tenant, User
from app.services.documents import Enqueue, enqueue_or_mark_failed

logger = logging.getLogger(__name__)

POLICY_DIR = Path(__file__).parent / "policies"
# (title, file in POLICY_DIR). Every tenant gets the same demo policies.
POLICIES = (
    ("Return and exchange policy", "return-policy.md"),
    ("Refund policy", "refund-policy.md"),
    ("Shipping policy", "shipping-policy.md"),
    ("Size guide", "size-guide.md"),
)


class SeedError(RuntimeError):
    pass


@dataclass(frozen=True)
class TenantSeed:
    name: str
    slug: str
    sku_prefix: str
    email_domain: str
    price_percent: int
    # Sites allowed to embed the chat widget: the local demo page (make widget-demo).
    widget_origins: tuple[str, ...] = ()


DEMO_WIDGET_ORIGINS = ("http://localhost:8080", "http://127.0.0.1:8080")

TENANTS = (
    TenantSeed("Drapeo", "drapeo", "DRP", "drapeo.demo", 100, DEMO_WIDGET_ORIGINS),
    TenantSeed("Saanjh Studio", "saanjh", "SNJ", "saanjh.demo", 110),
)

CUSTOMER_LOCAL_PARTS = ("customer", "customer2", "customer3")

SIZES = {
    "kurtas": ("S", "M", "L", "XL"),
    "shirts": ("S", "M", "L", "XL"),
    "t-shirts": ("S", "M", "L", "XL"),
    "jeans": ("28", "30", "32", "34"),
    "dresses": ("XS", "S", "M", "L"),
    "sarees": ("Free size",),
    "footwear": ("6", "7", "8", "9"),
    "innerwear": ("S", "M", "L"),
    "accessories": ("One size",),
}


@dataclass(frozen=True)
class ProductSeed:
    key: str
    name: str
    category: str
    price_rupees: int
    colours: tuple[str, ...]
    description: str


# fmt: off
CATALOG = (
    ProductSeed("kurta-straight", "Cotton Straight Kurta", "kurtas", 1499, ("Indigo", "Ivory"),
                "Breathable cotton kurta with a straight cut and side slits."),
    ProductSeed("kurta-chikankari", "Chikankari Kurta", "kurtas", 2499, ("White",),
                "Hand-embroidered chikankari on soft mulmul cotton."),
    ProductSeed("kurta-linen", "Linen Short Kurta", "kurtas", 1799, ("Sage", "Sand"),
                "Short linen kurta that pairs with jeans or chinos."),
    ProductSeed("kurta-aline", "Printed A-line Kurta", "kurtas", 1299, ("Rust",),
                "Block-printed A-line kurta with three-quarter sleeves."),
    ProductSeed("shirt-oxford", "Oxford Cotton Shirt", "shirts", 1599, ("Sky", "White"),
                "Button-down oxford shirt in a regular fit."),
    ProductSeed("shirt-resort", "Linen Resort Shirt", "shirts", 1899, ("Olive",),
                "Camp-collar linen shirt for warm days."),
    ProductSeed("shirt-striped", "Striped Formal Shirt", "shirts", 1399, ("Navy stripe",),
                "Crisp poplin shirt with fine stripes."),
    ProductSeed("shirt-denim", "Denim Overshirt", "shirts", 2199, ("Mid blue",),
                "Midweight denim overshirt with two chest pockets."),
    ProductSeed("tee-crew", "Classic Crew Tee", "t-shirts", 599, ("Black", "White", "Grey"),
                "Everyday combed-cotton crew-neck tee."),
    ProductSeed("tee-polo", "Pique Polo", "t-shirts", 899, ("Navy",),
                "Cotton pique polo with a ribbed collar."),
    ProductSeed("tee-graphic", "Oversized Graphic Tee", "t-shirts", 799, ("Off-white",),
                "Relaxed drop-shoulder tee with a screen-printed graphic."),
    ProductSeed("tee-henley", "Henley Tee", "t-shirts", 699, ("Charcoal",),
                "Long-sleeve henley in slub cotton."),
    ProductSeed("jeans-slim", "Slim Fit Jeans", "jeans", 1999, ("Dark wash",),
                "Stretch denim with a slim, tapered leg."),
    ProductSeed("jeans-straight", "Relaxed Straight Jeans", "jeans", 2199, ("Light wash",),
                "Rigid denim with a relaxed straight leg."),
    ProductSeed("jeans-mom", "High-rise Mom Jeans", "jeans", 2299, ("Mid wash",),
                "High-rise jeans with a tapered ankle."),
    ProductSeed("dress-midi", "Tiered Midi Dress", "dresses", 2499, ("Mustard", "Teal"),
                "Flowing tiered midi in printed viscose."),
    ProductSeed("dress-wrap", "Wrap Dress", "dresses", 2199, ("Plum",),
                "Wrap dress with a tie waist and flutter sleeves."),
    ProductSeed("dress-shirt", "Shirt Dress", "dresses", 1999, ("Chambray",),
                "Belted cotton shirt dress that falls below the knee."),
    ProductSeed("saree-handloom", "Handloom Cotton Saree", "sarees", 3499, ("Red", "Mustard"),
                "Handwoven cotton saree with a contrast border, blouse piece included."),
    ProductSeed("saree-chanderi", "Chanderi Silk Saree", "sarees", 5999, ("Gold",),
                "Lightweight chanderi silk with zari buttis."),
    ProductSeed("saree-georgette", "Printed Georgette Saree", "sarees", 2799, ("Teal",),
                "Fluid georgette saree with an all-over floral print."),
    ProductSeed("shoe-kolhapuri", "Leather Kolhapuri Sandals", "footwear", 1499, ("Tan",),
                "Handcrafted leather kolhapuris with a cushioned footbed."),
    ProductSeed("shoe-sneaker", "Canvas Sneakers", "footwear", 1799, ("White", "Black"),
                "Low-top canvas sneakers with a vulcanised sole."),
    ProductSeed("shoe-mules", "Block Heel Mules", "footwear", 2199, ("Nude",),
                "Square-toe mules on a 5 cm block heel."),
    ProductSeed("inner-briefs", "Everyday Cotton Briefs (Pack of 3)", "innerwear", 499,
                ("Assorted",), "Soft cotton briefs with a covered waistband."),
    ProductSeed("inner-bra", "Seamless T-shirt Bra", "innerwear", 799, ("Black", "Nude"),
                "Lightly padded seamless bra that disappears under tees."),
    ProductSeed("inner-boxers", "Cotton Boxer Shorts", "innerwear", 599, ("Checks",),
                "Woven cotton boxers with an elastic waist."),
    ProductSeed("acc-tote", "Jute Tote Bag", "accessories", 899, ("Natural",),
                "Sturdy jute tote with cotton handles and an inner pocket."),
    ProductSeed("acc-pocket-square", "Silk Pocket Square", "accessories", 499, ("Paisley",),
                "Hand-rolled silk pocket square."),
    ProductSeed("acc-belt", "Woven Leather Belt", "accessories", 999, ("Brown",),
                "Braided leather belt with a brushed buckle."),
)
# fmt: on

# These products start with every variant out of stock, so the grid shows that state.
SOLD_OUT = {"shirt-denim", "saree-chanderi"}

# Hours after the order was placed at which each fulfilment step happens.
STEP_OFFSET_HOURS = {
    OrderStatus.PLACED: 0,
    OrderStatus.PACKED: 8,
    OrderStatus.SHIPPED: 26,
    OrderStatus.OUT_FOR_DELIVERY: 74,
    OrderStatus.DELIVERED: 82,
}


@dataclass(frozen=True)
class OrderSeed:
    customer: int
    status: OrderStatus
    # Days before now that the latest step happened (delivery, cancellation or current step).
    days_ago: float
    items: tuple[tuple[str, int, int], ...]  # (product key, variant index, quantity)
    cancelled_after: OrderStatus = OrderStatus.PLACED


D, C = OrderStatus.DELIVERED, OrderStatus.CANCELLED
ORDERS = (
    OrderSeed(0, D, 5, (("kurta-straight", 1, 1), ("inner-briefs", 1, 1))),
    OrderSeed(0, D, 30, (("jeans-slim", 2, 1),)),
    OrderSeed(0, D, 13, (("dress-midi", 2, 1),)),
    OrderSeed(0, D, 15, (("shoe-sneaker", 1, 1), ("tee-crew", 1, 2))),
    OrderSeed(0, OrderStatus.SHIPPED, 1, (("shirt-oxford", 2, 1),)),
    OrderSeed(0, OrderStatus.OUT_FOR_DELIVERY, 0.25, (("acc-tote", 0, 1),)),
    OrderSeed(0, OrderStatus.PLACED, 0.1, (("saree-handloom", 0, 1),)),
    OrderSeed(0, C, 10, (("tee-graphic", 1, 1),)),
    OrderSeed(1, D, 5, (("shirt-resort", 1, 1),)),
    OrderSeed(1, D, 30, (("saree-georgette", 0, 1), ("acc-pocket-square", 0, 2))),
    OrderSeed(1, D, 2, (("inner-bra", 1, 1),)),
    OrderSeed(1, OrderStatus.PACKED, 0.3, (("kurta-linen", 2, 1),)),
    OrderSeed(1, OrderStatus.SHIPPED, 2, (("jeans-straight", 1, 1),)),
    OrderSeed(1, C, 3, (("dress-wrap", 1, 1),), cancelled_after=OrderStatus.PACKED),
    OrderSeed(1, OrderStatus.PLACED, 0.05, (("tee-polo", 2, 1), ("acc-belt", 0, 1))),
    OrderSeed(2, D, 5, (("shoe-kolhapuri", 2, 1),)),
    OrderSeed(2, D, 30, (("kurta-chikankari", 1, 1),)),
    OrderSeed(2, D, 45, (("inner-boxers", 1, 3),)),
    OrderSeed(2, OrderStatus.OUT_FOR_DELIVERY, 0.2, (("tee-henley", 1, 1),)),
    OrderSeed(2, OrderStatus.PACKED, 0.5, (("shoe-mules", 1, 1),)),
)


def _price_paise(product: ProductSeed, tenant: TenantSeed) -> int:
    """Scales the base price for the tenant and rounds to a price ending in 99 rupees."""
    rupees = product.price_rupees * tenant.price_percent // 100
    return (rupees // 100 * 100 + 99) * 100


def _stock(product_index: int, variant_index: int, key: str) -> int:
    if key in SOLD_OUT:
        return 0
    stock = (product_index * 7 + variant_index * 5) % 13
    return 0 if stock == 4 else stock + 1


def _order_times(spec: OrderSeed, now: datetime) -> dict[str, datetime]:
    latest_at = now - timedelta(days=spec.days_ago)
    if spec.status is OrderStatus.CANCELLED:
        last_reached, cancelled_delay = spec.cancelled_after, timedelta(hours=4)
    else:
        last_reached, cancelled_delay = spec.status, timedelta(0)
    placed_at = latest_at - cancelled_delay - timedelta(hours=STEP_OFFSET_HOURS[last_reached])
    times = {
        f"{step.value}_at": placed_at + timedelta(hours=STEP_OFFSET_HOURS[step])
        for step in FULFILMENT_STEPS[: FULFILMENT_STEPS.index(last_reached) + 1]
    }
    if spec.status is OrderStatus.CANCELLED:
        times["cancelled_at"] = latest_at
    return times


class _Seeder:
    def __init__(
        self,
        session: AsyncSession,
        storage: Storage,
        password_hash: str,
        now: datetime,
    ) -> None:
        self.session = session
        self.storage = storage
        self.password_hash = password_hash
        self.now = now
        self.created = 0
        self.updated = 0
        self.origins_added = 0
        self.new_documents: list[Document] = []

    def add(self, *rows: object) -> None:
        self.session.add_all(rows)
        self.created += len(rows)

    async def tenant(self, spec: TenantSeed) -> Tenant:
        tenant = await self.session.scalar(select(Tenant).where(Tenant.slug == spec.slug))
        if tenant is None:
            tenant = Tenant(
                name=spec.name,
                slug=spec.slug,
                widget_key=secrets.token_urlsafe(24),
                widget_allowed_origins=list(spec.widget_origins),
            )
            self.add(tenant)
            await self.session.flush()
            return tenant
        # Only adds missing demo origins; origins an admin added are kept.
        missing = [o for o in spec.widget_origins if o not in tenant.widget_allowed_origins]
        if missing:
            tenant.widget_allowed_origins = [*tenant.widget_allowed_origins, *missing]
            self.origins_added += len(missing)
            await self.session.flush()
        return tenant

    async def user(self, tenant: Tenant, email: str, role: Role) -> User:
        user = await self.session.scalar(
            select(User).where(User.tenant_id == tenant.id, User.email == email)
        )
        if user is None:
            user = User(
                tenant_id=tenant.id, email=email, password_hash=self.password_hash, role=role.value
            )
            self.add(user)
            await self.session.flush()
        elif user.role != role.value:
            raise SeedError(f"{email} already exists with role {user.role}, expected {role.value}")
        return user

    async def catalog(self, tenant: Tenant, spec: TenantSeed) -> dict[str, Product]:
        existing = {
            product.sku: product
            for product in await self.session.scalars(
                select(Product)
                .where(Product.tenant_id == tenant.id)
                .options(selectinload(Product.variants))
            )
        }
        by_key: dict[str, Product] = {}
        for index, item in enumerate(CATALOG):
            sku = f"{spec.sku_prefix}-{item.key.upper()}"
            product = existing.get(sku)
            if product is None:
                product = Product(
                    tenant_id=tenant.id,
                    sku=sku,
                    name=item.name,
                    category=item.category,
                    description=item.description,
                    image_url=f"/products/{item.category}.svg",
                    price_paise=_price_paise(item, spec),
                )
                product.variants = [
                    ProductVariant(
                        tenant_id=tenant.id,
                        size=size,
                        colour=colour,
                        stock=_stock(index, position, item.key),
                        position=position,
                    )
                    for position, (colour, size) in enumerate(
                        (colour, size) for colour in item.colours for size in SIZES[item.category]
                    )
                ]
                self.add(product, *product.variants)
            by_key[item.key] = product
        await self.session.flush()
        return by_key

    async def orders(
        self, tenant: Tenant, spec: TenantSeed, customers: list[User], products: dict[str, Product]
    ) -> None:
        numbers = set(
            await self.session.scalars(
                select(Order.order_number).where(Order.tenant_id == tenant.id)
            )
        )
        for index, order_spec in enumerate(ORDERS):
            number = f"{spec.sku_prefix}-{10001 + index}"
            if number in numbers:
                continue
            items = []
            for position, (key, variant_index, quantity) in enumerate(order_spec.items):
                product = products[key]
                variant = product.variants[variant_index % len(product.variants)]
                items.append(
                    OrderItem(
                        tenant_id=tenant.id,
                        variant_id=variant.id,
                        quantity=quantity,
                        price_paise=product.price_paise,
                        position=position,
                    )
                )
            order = Order(
                tenant_id=tenant.id,
                customer_id=customers[order_spec.customer].id,
                order_number=number,
                status=order_spec.status.value,
                total_paise=sum(item.price_paise * item.quantity for item in items),
                **_order_times(order_spec, self.now),
            )
            order.items = items
            self.add(order, *items)
        await self.session.flush()

    async def policies(self, tenant: Tenant) -> None:
        rows = list(
            await self.session.scalars(
                select(Document)
                .where(Document.tenant_id == tenant.id)
                .order_by(Document.created_at, Document.id)
            )
        )
        by_hash = {document.content_hash: document for document in rows}
        by_title: dict[str, Document] = {}
        for document in rows:
            by_title.setdefault(document.title, document)  # the oldest one wins
        for title, filename in POLICIES:
            data = (POLICY_DIR / filename).read_bytes()
            content_hash = hashlib.sha256(data).hexdigest()
            document = by_title.get(title)
            if document is not None and document.content_hash == content_hash:
                # The database survived but the uploads folder didn't: restore the file.
                if not self.storage.exists(document.storage_key):
                    self.storage.save(document.storage_key, data)
                continue
            if document is not None:
                self.update_policy(document, by_hash.get(content_hash), filename, data)
                continue
            if content_hash in by_hash:
                continue  # an admin uploaded the same text under another title
            document_id = uuid.uuid4()
            key = self.storage.key_for(tenant.id, document_id, "md")
            self.storage.save(key, data)
            document = Document(
                id=document_id,
                tenant_id=tenant.id,
                title=title,
                filename=filename,
                kind=DocumentKind.MARKDOWN.value,
                size_bytes=len(data),
                content_hash=content_hash,
                storage_key=key,
                status=DocumentStatus.QUEUED.value,
            )
            self.add(document)
            self.new_documents.append(document)

    def update_policy(
        self, document: Document, same_text: Document | None, filename: str, data: bytes
    ) -> None:
        """Replaces the text of a seeded policy in place, keeping its id and storage key.

        The old chunks keep answering questions until ingestion swaps in the new ones.
        """
        if same_text is not None:
            raise SeedError(
                f"Cannot update '{document.title}': its new text is already stored as "
                f"'{same_text.title}'. Delete one of the two documents and seed again."
            )
        self.storage.save(document.storage_key, data)
        document.filename = filename
        document.size_bytes = len(data)
        document.content_hash = hashlib.sha256(data).hexdigest()
        document.status = DocumentStatus.QUEUED.value
        document.error = None
        document.attempts = 0
        self.updated += 1
        self.new_documents.append(document)


async def seed(
    session: AsyncSession,
    settings: Settings,
    *,
    storage: Storage | None = None,
    enqueue: Enqueue | None = None,
) -> bool:
    """Create or complete the demo tenants. Returns False if nothing was missing or changed.

    Rows are matched by natural keys (tenant slug, email, SKU, order number, policy title),
    so running it again never duplicates data. The only rows it changes are policy
    documents whose file in POLICY_DIR was edited (the text is replaced in place) and the
    widget's allowed origins, which get any missing demo origins. New and
    updated policy documents are queued for ingestion with ``enqueue`` after commit;
    without it they stay queued.
    """
    if settings.app_env == "production" and not settings.demo_mode:
        raise SeedError("Refusing to seed demo data when APP_ENV=production (unless DEMO_MODE)")
    if settings.seed_demo_password is None or not settings.seed_demo_password.get_secret_value():
        raise SeedError("SEED_DEMO_PASSWORD must be set to seed demo users")

    seeder = _Seeder(
        session,
        storage or get_storage(settings),
        hash_password(settings.seed_demo_password.get_secret_value()),
        datetime.now(UTC),
    )
    for spec in TENANTS:
        tenant = await seeder.tenant(spec)
        await seeder.user(tenant, f"admin@{spec.email_domain}", Role.ADMIN)
        await seeder.user(tenant, f"agent@{spec.email_domain}", Role.AGENT)
        customers = [
            await seeder.user(tenant, f"{local}@{spec.email_domain}", Role.CUSTOMER)
            for local in CUSTOMER_LOCAL_PARTS
        ]
        products = await seeder.catalog(tenant, spec)
        await seeder.orders(tenant, spec, customers, products)
        await seeder.policies(tenant)
    await session.commit()
    if enqueue is not None:
        for document in seeder.new_documents:
            await enqueue_or_mark_failed(session, enqueue, document)
    if seeder.updated:
        logger.info("seed updated policy documents", extra={"documents": seeder.updated})
    return seeder.created > 0 or seeder.updated > 0 or seeder.origins_added > 0


async def main() -> None:
    from app.db.session import SessionLocal, engine
    from app.workers.tasks import enqueue_ingestion

    try:
        async with SessionLocal() as session:
            changed = await seed(session, get_settings(), enqueue=enqueue_ingestion)
    finally:
        await engine.dispose()
    if changed:
        names = ", ".join(spec.slug for spec in TENANTS)
        print(
            f"Seeded demo tenants ({names}): added anything missing and refreshed edited "
            "policy documents. Run the Celery worker to process the documents."
        )
    else:
        print("Seed skipped: demo tenants are already complete")


if __name__ == "__main__":
    asyncio.run(main())
