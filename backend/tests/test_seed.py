import hashlib
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload
from tests.documents_helpers import session_factory_for, upload_storage

from app.core.config import get_settings
from app.core.order_status import OrderStatus
from app.core.security import verify_password
from app.db.seed import DEMO_WIDGET_ORIGINS, POLICIES, POLICY_DIR, SeedError, seed
from app.llm.embeddings import FakeEmbedder
from app.models import Chunk, Document, Order, OrderItem, Product, ProductVariant, Tenant, User
from app.services.ingestion import ingest_document

TEST_PASSWORD = "test-only-password"
DEMO_SLUGS = ("drapeo", "saanjh")


def seed_settings(**overrides):
    values = {"seed_demo_password": SecretStr(TEST_PASSWORD), "app_env": "test", **overrides}
    return get_settings().model_copy(update=values)


async def _count(session, model, tenant_id) -> int:
    return await session.scalar(
        select(func.count()).select_from(model).where(model.tenant_id == tenant_id)
    )


async def test_seed_creates_drapeo_tenant_with_scoped_data(db_session) -> None:
    assert await seed(db_session, seed_settings()) is True

    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
    assert tenant is not None
    assert len(tenant.widget_key) >= 24

    users = (await db_session.scalars(select(User).where(User.tenant_id == tenant.id))).all()
    assert sorted(user.role for user in users) == [
        "admin",
        "agent",
        "customer",
        "customer",
        "customer",
    ]
    assert "customer@drapeo.demo" in {user.email for user in users}
    assert all(verify_password(TEST_PASSWORD, user.password_hash) for user in users)

    order = await db_session.scalar(
        select(Order).where(Order.tenant_id == tenant.id, Order.delivered_at.is_not(None))
    )
    assert order is not None
    assert isinstance(order.total_paise, int)
    assert order.delivered_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize("slug", DEMO_SLUGS)
async def test_seed_creates_two_tenants_with_full_catalog_and_orders(db_session, slug) -> None:
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == slug))
    assert tenant is not None

    assert await _count(db_session, Product, tenant.id) == 30
    assert await _count(db_session, Order, tenant.id) == 20
    customers = await db_session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.tenant_id == tenant.id, User.role == "customer")
    )
    assert customers == 3

    statuses = Counter(
        await db_session.scalars(select(Order.status).where(Order.tenant_id == tenant.id))
    )
    assert set(statuses) == {status.value for status in OrderStatus}

    in_stock = await db_session.scalars(
        select(ProductVariant.stock).where(ProductVariant.tenant_id == tenant.id)
    )
    stocks = list(in_stock)
    assert any(stock == 0 for stock in stocks) and any(stock > 0 for stock in stocks)


@pytest.mark.parametrize("slug", DEMO_SLUGS)
async def test_seed_orders_delivered_5_and_30_days_ago(db_session, slug) -> None:
    before = datetime.now(UTC)
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == slug))
    delivered = await db_session.scalars(
        select(Order.delivered_at).where(
            Order.tenant_id == tenant.id, Order.status == OrderStatus.DELIVERED.value
        )
    )
    ages = {round((before - at).total_seconds() / 86400) for at in delivered}
    assert {5, 30} <= ages


async def test_seed_orders_are_internally_consistent(db_session) -> None:
    await seed(db_session, seed_settings())
    orders = (
        await db_session.scalars(
            select(Order).options(selectinload(Order.items).selectinload(OrderItem.variant))
        )
    ).all()
    assert len(orders) >= 40
    customers = {
        user.id: user
        for user in await db_session.scalars(select(User).where(User.role == "customer"))
    }
    for order in orders:
        assert order.items, order.order_number
        assert order.total_paise == sum(i.price_paise * i.quantity for i in order.items)
        assert order.customer_id in customers
        assert customers[order.customer_id].tenant_id == order.tenant_id
        for item in order.items:
            assert item.tenant_id == order.tenant_id
            assert item.variant.tenant_id == order.tenant_id
        if order.status == OrderStatus.CANCELLED.value:
            assert order.cancelled_at is not None and order.delivered_at is None
        if order.delivered_at is not None:
            assert order.placed_at < order.shipped_at < order.delivered_at


async def test_seed_is_idempotent(db_session) -> None:
    assert await seed(db_session, seed_settings()) is True

    async def snapshot() -> dict[str, int]:
        return {
            model.__tablename__: await db_session.scalar(select(func.count()).select_from(model))
            for model in (Tenant, User, Product, ProductVariant, Order, OrderItem, Document)
        }

    first = await snapshot()
    assert await seed(db_session, seed_settings()) is False
    assert await snapshot() == first
    count = await db_session.scalar(
        select(func.count()).select_from(Tenant).where(Tenant.slug == "drapeo")
    )
    assert count == 1


async def test_seed_allows_the_widget_demo_page_for_drapeo_only(db_session) -> None:
    await seed(db_session, seed_settings())
    drapeo = await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo"))
    saanjh = await db_session.scalar(select(Tenant).where(Tenant.slug == "saanjh"))
    assert drapeo.widget_allowed_origins == list(DEMO_WIDGET_ORIGINS)
    assert saanjh.widget_allowed_origins == []

    # An admin's origins are kept; only missing demo origins come back.
    drapeo.widget_allowed_origins = ["https://shop.drapeo.example", DEMO_WIDGET_ORIGINS[1]]
    await db_session.flush()
    assert await seed(db_session, seed_settings()) is True
    await db_session.refresh(drapeo)
    assert drapeo.widget_allowed_origins == [
        "https://shop.drapeo.example",
        DEMO_WIDGET_ORIGINS[1],
        DEMO_WIDGET_ORIGINS[0],
    ]
    assert await seed(db_session, seed_settings()) is False


async def test_seed_completes_a_partially_seeded_tenant(db_session) -> None:
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == "saanjh"))
    newest = await db_session.scalar(
        select(Order).where(Order.tenant_id == tenant.id).order_by(Order.order_number.desc())
    )
    await db_session.delete(newest)
    await db_session.flush()

    assert await seed(db_session, seed_settings()) is True
    assert await _count(db_session, Order, tenant.id) == 20


async def test_seed_refuses_production(db_session) -> None:
    with pytest.raises(SeedError, match="production"):
        await seed(db_session, seed_settings(app_env="production"))
    assert await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo")) is None


async def test_seed_requires_password_from_environment(db_session) -> None:
    with pytest.raises(SeedError, match="SEED_DEMO_PASSWORD"):
        await seed(db_session, seed_settings(seed_demo_password=None))
    assert await db_session.scalar(select(Tenant).where(Tenant.slug == "drapeo")) is None


@pytest.mark.parametrize("slug", DEMO_SLUGS)
async def test_seed_stores_policy_documents_per_tenant(db_session, slug) -> None:
    await seed(db_session, seed_settings())
    tenant = await db_session.scalar(select(Tenant).where(Tenant.slug == slug))
    documents = (
        await db_session.scalars(select(Document).where(Document.tenant_id == tenant.id))
    ).all()

    assert sorted(d.title for d in documents) == sorted(title for title, _ in POLICIES)
    storage = upload_storage()
    for document in documents:
        assert document.status == "queued"
        assert document.kind == "markdown"
        assert document.storage_key.startswith(f"{tenant.id}/")
        data = storage.read(document.storage_key)
        assert hashlib.sha256(data).hexdigest() == document.content_hash
        assert document.size_bytes == len(data)


def test_seeded_policies_match_the_spec() -> None:
    returns = (POLICY_DIR / "return-policy.md").read_text()
    refunds = (POLICY_DIR / "refund-policy.md").read_text()
    assert "within 14 days of delivery" in returns
    assert "delivery date shown on your order is day 0" in returns
    assert "day 14 is the last day" in returns and "11:59 pm IST" in returns
    assert "delivered on 1 March can be returned or exchanged until 11:59 pm IST on 15 March" in (
        returns
    )
    assert "Innerwear is not returnable" in returns
    assert "only possible if the new size is in stock" in returns
    assert "Every refund needs approval from a support agent" in refunds
    assert "can't approve or issue a refund" in refunds
    shipping = (POLICY_DIR / "shipping-policy.md").read_text()
    for stage in ("Placed", "Packed", "Shipped", "Out for delivery", "Delivered"):
        assert stage in shipping
    sizes = (POLICY_DIR / "size-guide.md").read_text()
    for size in ("XS", "XL", "28", "34", "Free size", "UK size"):
        assert size.lower() in sizes.lower()


async def test_seed_enqueues_new_policies_once(db_session) -> None:
    enqueued: list[tuple] = []

    assert await seed(db_session, seed_settings(), enqueue=lambda t, d: enqueued.append((t, d)))
    assert len(enqueued) == len(DEMO_SLUGS) * len(POLICIES)

    enqueued.clear()
    assert (
        await seed(db_session, seed_settings(), enqueue=lambda t, d: enqueued.append((t, d)))
        is False
    )
    assert enqueued == []


async def test_seed_marks_policies_failed_when_the_queue_is_down(db_session) -> None:
    def broken(tenant_id, document_id):
        raise ConnectionError("broker down")

    await seed(db_session, seed_settings(), enqueue=broken)

    statuses = set(await db_session.scalars(select(Document.status)))
    assert statuses == {"failed"}


async def test_seed_restores_a_missing_policy_file(db_session) -> None:
    await seed(db_session, seed_settings())
    document = await db_session.scalar(select(Document).limit(1))
    storage = upload_storage()
    storage.delete(document.storage_key)

    assert await seed(db_session, seed_settings()) is False
    assert storage.exists(document.storage_key)


RETURN_TITLE = "Return and exchange policy"
OLD_SENTENCE = "Items should be unused and unwashed"
NEW_SENTENCE = "Items should be unworn and unwashed, with every tag still attached."


@pytest.fixture
def policy_dir(tmp_path, monkeypatch):
    """A writable copy of the policy files that the seed reads instead of the real ones."""
    for _, filename in POLICIES:
        (tmp_path / filename).write_bytes((POLICY_DIR / filename).read_bytes())
    monkeypatch.setattr("app.db.seed.POLICY_DIR", tmp_path)
    return tmp_path


def edit_return_policy(policy_dir) -> None:
    path = policy_dir / "return-policy.md"
    text = path.read_text()
    assert OLD_SENTENCE in text
    path.write_text(text.replace(OLD_SENTENCE, NEW_SENTENCE))


async def _ingest(db_session, document: Document) -> None:
    result = await ingest_document(
        session_factory_for(db_session),
        upload_storage(),
        FakeEmbedder(),
        document.tenant_id,
        document.id,
    )
    assert result.outcome == "ready"


async def _return_policies(db_session) -> list[Document]:
    return list(
        await db_session.scalars(
            select(Document).where(Document.title == RETURN_TITLE).order_by(Document.tenant_id)
        )
    )


async def test_seed_updates_an_edited_policy_in_place(db_session, policy_dir) -> None:
    await seed(db_session, seed_settings())
    before = await _return_policies(db_session)
    assert len(before) == len(DEMO_SLUGS)
    ids = [(d.id, d.storage_key, d.content_hash) for d in before]
    total = await db_session.scalar(select(func.count()).select_from(Document))

    edit_return_policy(policy_dir)
    enqueued: list[tuple] = []
    assert await seed(db_session, seed_settings(), enqueue=lambda t, d: enqueued.append((t, d)))

    after = await _return_policies(db_session)
    assert [(d.id, d.storage_key) for d in after] == [(i, key) for i, key, _ in ids]
    assert await db_session.scalar(select(func.count()).select_from(Document)) == total
    # Only the edited policy is queued again, once per tenant.
    assert sorted(enqueued) == sorted((d.tenant_id, d.id) for d in after)
    storage = upload_storage()
    for document, (_, _, old_hash) in zip(after, ids, strict=True):
        data = storage.read(document.storage_key)
        assert NEW_SENTENCE.encode() in data
        assert document.content_hash == hashlib.sha256(data).hexdigest() != old_hash
        assert document.size_bytes == len(data)
        assert (document.status, document.error, document.attempts) == ("queued", None, 0)

    enqueued.clear()
    assert (
        await seed(db_session, seed_settings(), enqueue=lambda t, d: enqueued.append((t, d)))
        is False
    )
    assert enqueued == []


async def test_reingesting_an_updated_policy_replaces_its_chunks(db_session, policy_dir) -> None:
    await seed(db_session, seed_settings())
    for document in await _return_policies(db_session):
        await _ingest(db_session, document)

    edit_return_policy(policy_dir)
    await seed(db_session, seed_settings())
    for document in await _return_policies(db_session):
        await _ingest(db_session, document)
        await db_session.refresh(document)
        assert document.status == "ready"
        chunks = "\n".join(
            await db_session.scalars(
                select(Chunk.content).where(
                    Chunk.tenant_id == document.tenant_id, Chunk.document_id == document.id
                )
            )
        )
        assert NEW_SENTENCE in chunks and OLD_SENTENCE not in chunks
        assert document.chunk_count >= 3


async def test_seed_updates_the_oldest_document_with_the_policy_title(
    db_session, policy_dir
) -> None:
    await seed(db_session, seed_settings())
    seeded = (await _return_policies(db_session))[0]
    copy = Document(
        tenant_id=seeded.tenant_id,
        title=RETURN_TITLE,
        filename="admin-copy.md",
        kind="markdown",
        size_bytes=1,
        content_hash="0" * 64,
        storage_key=f"{seeded.tenant_id}/admin-copy.md",
        status="ready",
        created_at=seeded.created_at + timedelta(days=1),
    )
    db_session.add(copy)
    await db_session.flush()

    edit_return_policy(policy_dir)
    await seed(db_session, seed_settings())
    await db_session.refresh(seeded)
    await db_session.refresh(copy)
    assert NEW_SENTENCE.encode() in upload_storage().read(seeded.storage_key)
    assert seeded.status == "queued"
    assert (copy.content_hash, copy.status, copy.filename) == ("0" * 64, "ready", "admin-copy.md")


async def test_seed_refuses_an_update_that_would_duplicate_another_document(
    db_session, policy_dir
) -> None:
    await seed(db_session, seed_settings())
    (policy_dir / "return-policy.md").write_bytes((policy_dir / "refund-policy.md").read_bytes())

    with pytest.raises(SeedError, match="already stored as 'Refund policy'"):
        await seed(db_session, seed_settings())


async def test_seeded_policies_ingest_with_the_fake_embedder(db_session) -> None:
    await seed(db_session, seed_settings())
    documents = (await db_session.scalars(select(Document))).all()
    for document in documents:
        result = await ingest_document(
            session_factory_for(db_session),
            upload_storage(),
            FakeEmbedder(),
            document.tenant_id,
            document.id,
        )
        assert result.outcome == "ready", document.title
        assert result.chunk_count >= 3
