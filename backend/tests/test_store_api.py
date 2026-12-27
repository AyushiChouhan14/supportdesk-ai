import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from tests.helpers import access_token_for, bearer, make_tenant, make_user

from app.core.order_status import OrderStatus
from app.core.roles import Role
from app.models import Order, OrderItem, Product, ProductVariant, Tenant, User
from app.services.orders import build_timeline

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


async def make_product(
    session: AsyncSession,
    tenant: Tenant,
    name: str,
    *,
    price_paise: int = 99_900,
    stocks: tuple[int, ...] = (3, 0),
    category: str = "shirts",
) -> Product:
    product = Product(
        tenant_id=tenant.id,
        sku=f"SKU-{uuid.uuid4().hex[:10]}",
        name=name,
        category=category,
        description=f"{name} description",
        image_url=f"/products/{category}.svg",
        price_paise=price_paise,
    )
    product.variants = [
        ProductVariant(
            tenant_id=tenant.id, size=size, colour="Plum", stock=stock, position=position
        )
        for position, (size, stock) in enumerate(zip(("S", "M", "L", "XL"), stocks, strict=False))
    ]
    session.add(product)
    await session.flush()
    return product


async def make_order(
    session: AsyncSession,
    customer: User,
    variant: ProductVariant,
    *,
    number: str,
    status: OrderStatus = OrderStatus.SHIPPED,
    placed_at: datetime = NOW,
    quantity: int = 2,
    price_paise: int = 99_900,
) -> Order:
    times: dict[str, datetime] = {}
    if status in (OrderStatus.SHIPPED, OrderStatus.DELIVERED):
        times = {"packed_at": placed_at + timedelta(hours=8)}
        times["shipped_at"] = placed_at + timedelta(days=1)
    if status is OrderStatus.DELIVERED:
        times["out_for_delivery_at"] = placed_at + timedelta(days=3)
        times["delivered_at"] = placed_at + timedelta(days=3, hours=6)
    order = Order(
        tenant_id=customer.tenant_id,
        customer_id=customer.id,
        order_number=number,
        status=status.value,
        total_paise=price_paise * quantity,
        placed_at=placed_at,
        **times,
    )
    order.items = [
        OrderItem(
            tenant_id=customer.tenant_id,
            variant_id=variant.id,
            quantity=quantity,
            price_paise=price_paise,
        )
    ]
    session.add(order)
    await session.flush()
    return order


@dataclass
class Store:
    a: Tenant
    b: Tenant
    a_customer: User
    a_other_customer: User
    a_agent: User
    a_admin: User
    b_customer: User
    a_shirt: Product
    a_sold_out: Product
    b_product: Product
    a_order: Order
    a_older_order: Order
    a_other_customers_order: Order
    b_order: Order


@pytest.fixture()
async def store(db_session: AsyncSession) -> Store:
    a = await make_tenant(db_session, "alpha")
    b = await make_tenant(db_session, "beta")
    a_customer = await make_user(db_session, a, "customer@alpha.example.com", Role.CUSTOMER)
    a_other = await make_user(db_session, a, "other@alpha.example.com", Role.CUSTOMER)
    b_customer = await make_user(db_session, b, "customer@beta.example.com", Role.CUSTOMER)
    a_shirt = await make_product(db_session, a, "Alpha Shirt")
    a_sold_out = await make_product(db_session, a, "Alpha Sold Out", stocks=(0, 0))
    b_product = await make_product(db_session, b, "Beta Secret Jacket")
    return Store(
        a=a,
        b=b,
        a_customer=a_customer,
        a_other_customer=a_other,
        a_agent=await make_user(db_session, a, "agent@alpha.example.com", Role.AGENT),
        a_admin=await make_user(db_session, a, "admin@alpha.example.com", Role.ADMIN),
        b_customer=b_customer,
        a_shirt=a_shirt,
        a_sold_out=a_sold_out,
        b_product=b_product,
        a_order=await make_order(db_session, a_customer, a_shirt.variants[0], number="A-1002"),
        a_older_order=await make_order(
            db_session,
            a_customer,
            a_shirt.variants[1],
            number="A-1001",
            status=OrderStatus.DELIVERED,
            placed_at=NOW - timedelta(days=10),
            quantity=1,
        ),
        a_other_customers_order=await make_order(
            db_session, a_other, a_shirt.variants[0], number="A-2001"
        ),
        b_order=await make_order(db_session, b_customer, b_product.variants[0], number="B-1001"),
    )


async def token(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    return bearer(await access_token_for(client, slug, email))


# --- products ---------------------------------------------------------------------------------


async def test_products_require_authentication(client: httpx.AsyncClient, store: Store) -> None:
    assert (await client.get("/products")).status_code == 401
    assert (await client.get(f"/products/{store.a_shirt.id}")).status_code == 401


async def test_products_are_scoped_to_the_token_tenant(
    client: httpx.AsyncClient, store: Store
) -> None:
    response = await client.get(
        "/products", headers=await token(client, "alpha", "customer@alpha.example.com")
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert [item["name"] for item in body["items"]] == ["Alpha Shirt", "Alpha Sold Out"]
    assert [item["in_stock"] for item in body["items"]] == [True, False]
    assert body["items"][0]["price_paise"] == 99_900
    assert response.headers["cache-control"] == "private, no-store"


async def test_products_ignore_tenant_in_query_string(
    client: httpx.AsyncClient, store: Store
) -> None:
    response = await client.get(
        f"/products?tenant_id={store.b.id}&tenant_slug=beta",
        headers=await token(client, "alpha", "customer@alpha.example.com"),
    )
    names = [item["name"] for item in response.json()["items"]]
    assert "Beta Secret Jacket" not in names


async def test_products_paginate(client: httpx.AsyncClient, store: Store) -> None:
    headers = await token(client, "alpha", "customer@alpha.example.com")
    page = (await client.get("/products?limit=1&offset=1", headers=headers)).json()
    assert page["total"] == 2
    assert [item["name"] for item in page["items"]] == ["Alpha Sold Out"]
    assert (page["limit"], page["offset"]) == (1, 1)
    for bad in ("limit=0", "limit=101", "offset=-1"):
        assert (await client.get(f"/products?{bad}", headers=headers)).status_code == 422


async def test_product_detail_lists_variants_in_order(
    client: httpx.AsyncClient, store: Store
) -> None:
    response = await client.get(
        f"/products/{store.a_shirt.id}",
        headers=await token(client, "alpha", "customer@alpha.example.com"),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["description"] == "Alpha Shirt description"
    assert [(v["size"], v["stock"]) for v in body["variants"]] == [("S", 3), ("M", 0)]
    assert body["in_stock"] is True


@pytest.mark.parametrize("email", ["agent@alpha.example.com", "admin@alpha.example.com"])
async def test_staff_can_browse_products(
    client: httpx.AsyncClient, store: Store, email: str
) -> None:
    headers = await token(client, "alpha", email)
    assert (await client.get("/products", headers=headers)).status_code == 200
    assert (await client.get(f"/products/{store.a_shirt.id}", headers=headers)).status_code == 200


async def test_another_tenants_product_is_not_found(
    client: httpx.AsyncClient, store: Store
) -> None:
    headers = await token(client, "alpha", "customer@alpha.example.com")
    cross = await client.get(f"/products/{store.b_product.id}", headers=headers)
    missing = await client.get(f"/products/{uuid.uuid4()}", headers=headers)
    assert cross.status_code == missing.status_code == 404
    assert cross.json() == missing.json() == {"detail": "Product not found"}


# --- orders -----------------------------------------------------------------------------------


async def test_orders_require_authentication(client: httpx.AsyncClient, store: Store) -> None:
    assert (await client.get("/orders")).status_code == 401
    assert (await client.get(f"/orders/{store.a_order.id}")).status_code == 401


async def test_customer_lists_only_their_own_orders_newest_first(
    client: httpx.AsyncClient, store: Store
) -> None:
    response = await client.get(
        "/orders", headers=await token(client, "alpha", "customer@alpha.example.com")
    )
    assert response.status_code == 200
    body = response.json()
    assert [order["order_number"] for order in body] == ["A-1002", "A-1001"]
    newest = body[0]
    assert newest["status"] == "shipped"
    assert newest["total_paise"] == 199_800
    assert newest["item_count"] == 2
    assert newest["preview_name"] == "Alpha Shirt"
    assert response.headers["cache-control"] == "private, no-store"


async def test_customer_reads_own_order_with_items_and_timeline(
    client: httpx.AsyncClient, store: Store
) -> None:
    response = await client.get(
        f"/orders/{store.a_order.id}",
        headers=await token(client, "alpha", "customer@alpha.example.com"),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["order_number"] == "A-1002"
    [item] = body["items"]
    assert (item["product_name"], item["size"], item["colour"]) == ("Alpha Shirt", "S", "Plum")
    assert (item["quantity"], item["price_paise"], item["line_total_paise"]) == (2, 99_900, 199_800)
    assert [(step["status"], step["reached"]) for step in body["timeline"]] == [
        ("placed", True),
        ("packed", True),
        ("shipped", True),
        ("out_for_delivery", False),
        ("delivered", False),
    ]
    assert body["timeline"][0]["at"] == "2026-12-20T10:00:00Z"


async def test_customer_cannot_read_another_customers_order(
    client: httpx.AsyncClient, store: Store
) -> None:
    headers = await token(client, "alpha", "customer@alpha.example.com")
    response = await client.get(f"/orders/{store.a_other_customers_order.id}", headers=headers)
    assert response.status_code == 404
    assert response.json() == {"detail": "Order not found"}
    listed = await client.get("/orders", headers=headers)
    assert "A-2001" not in {order["order_number"] for order in listed.json()}


async def test_customer_cannot_read_another_tenants_order(
    client: httpx.AsyncClient, store: Store
) -> None:
    headers = await token(client, "alpha", "customer@alpha.example.com")
    cross = await client.get(f"/orders/{store.b_order.id}", headers=headers)
    missing = await client.get(f"/orders/{uuid.uuid4()}", headers=headers)
    assert cross.status_code == missing.status_code == 404
    assert cross.json() == missing.json()


async def test_other_tenants_customer_cannot_read_this_tenants_order(
    client: httpx.AsyncClient, store: Store
) -> None:
    headers = await token(client, "beta", "customer@beta.example.com")
    assert (await client.get(f"/orders/{store.a_order.id}", headers=headers)).status_code == 404
    listed = await client.get("/orders", headers=headers)
    assert [order["order_number"] for order in listed.json()] == ["B-1001"]


@pytest.mark.parametrize("email", ["agent@alpha.example.com", "admin@alpha.example.com"])
async def test_staff_cannot_use_customer_order_endpoints(
    client: httpx.AsyncClient, store: Store, email: str
) -> None:
    headers = await token(client, "alpha", email)
    assert (await client.get("/orders", headers=headers)).status_code == 403
    assert (await client.get(f"/orders/{store.a_order.id}", headers=headers)).status_code == 403


async def test_malformed_order_id_is_rejected(client: httpx.AsyncClient, store: Store) -> None:
    headers = await token(client, "alpha", "customer@alpha.example.com")
    assert (await client.get("/orders/not-a-uuid", headers=headers)).status_code == 422


async def test_customer_with_no_orders_gets_empty_list(
    client: httpx.AsyncClient, store: Store, db_session: AsyncSession
) -> None:
    await make_user(db_session, store.a, "new@alpha.example.com", Role.CUSTOMER)
    response = await client.get(
        "/orders", headers=await token(client, "alpha", "new@alpha.example.com")
    )
    assert response.status_code == 200
    assert response.json() == []


# --- status timeline --------------------------------------------------------------------------


def _order(status: OrderStatus, **times: datetime) -> Order:
    return Order(status=status.value, placed_at=NOW, **times)


def test_timeline_for_delivered_order_reaches_every_step() -> None:
    delivered = NOW + timedelta(days=3)
    steps = build_timeline(
        _order(
            OrderStatus.DELIVERED,
            packed_at=NOW,
            shipped_at=NOW,
            out_for_delivery_at=NOW,
            delivered_at=delivered,
        )
    )
    assert all(step.reached for step in steps)
    assert steps[-1].status is OrderStatus.DELIVERED and steps[-1].at == delivered


def test_timeline_for_new_order_has_only_placed_reached() -> None:
    steps = build_timeline(_order(OrderStatus.PLACED))
    assert [step.reached for step in steps] == [True, False, False, False, False]
    assert all(step.at is None for step in steps[1:])


def test_timeline_for_cancelled_order_shows_reached_steps_then_cancellation() -> None:
    cancelled = NOW + timedelta(hours=12)
    steps = build_timeline(
        _order(OrderStatus.CANCELLED, packed_at=NOW + timedelta(hours=8), cancelled_at=cancelled)
    )
    assert [step.status for step in steps] == [
        OrderStatus.PLACED,
        OrderStatus.PACKED,
        OrderStatus.CANCELLED,
    ]
    assert steps[-1].at == cancelled and all(step.reached for step in steps)


# --- database-level tenant isolation ----------------------------------------------------------


async def _assert_rejected(session: AsyncSession, row: object) -> None:
    with pytest.raises(IntegrityError):
        async with session.begin_nested():
            session.add(row)
            await session.flush()


async def test_database_rejects_variant_for_another_tenants_product(
    db_session: AsyncSession, store: Store
) -> None:
    await _assert_rejected(
        db_session,
        ProductVariant(
            tenant_id=store.a.id, product_id=store.b_product.id, size="M", colour="Red", stock=1
        ),
    )


async def test_database_rejects_order_for_another_tenants_customer(
    db_session: AsyncSession, store: Store
) -> None:
    await _assert_rejected(
        db_session,
        Order(
            tenant_id=store.a.id,
            customer_id=store.b_customer.id,
            order_number="X-1",
            status="placed",
            total_paise=0,
        ),
    )


async def test_database_rejects_order_item_for_another_tenants_order(
    db_session: AsyncSession, store: Store
) -> None:
    await _assert_rejected(
        db_session,
        OrderItem(
            tenant_id=store.a.id,
            order_id=store.b_order.id,
            variant_id=store.a_shirt.variants[0].id,
            quantity=1,
            price_paise=100,
        ),
    )


async def test_database_rejects_order_item_for_another_tenants_variant(
    db_session: AsyncSession, store: Store
) -> None:
    await _assert_rejected(
        db_session,
        OrderItem(
            tenant_id=store.a.id,
            order_id=store.a_order.id,
            variant_id=store.b_product.variants[0].id,
            quantity=1,
            price_paise=100,
        ),
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "lost_in_space"},
        {"status": "delivered"},
        {"status": "cancelled"},
        {"total_paise": -1},
    ],
)
async def test_database_rejects_invalid_orders(
    db_session: AsyncSession, store: Store, overrides: dict[str, object]
) -> None:
    values: dict[str, object] = {
        "tenant_id": store.a.id,
        "customer_id": store.a_customer.id,
        "order_number": "X-2",
        "status": "placed",
        "total_paise": 0,
    } | overrides
    await _assert_rejected(db_session, Order(**values))


async def test_database_rejects_negative_stock_and_quantity(
    db_session: AsyncSession, store: Store
) -> None:
    await _assert_rejected(
        db_session,
        ProductVariant(
            tenant_id=store.a.id, product_id=store.a_shirt.id, size="XXL", colour="Red", stock=-1
        ),
    )
    await _assert_rejected(
        db_session,
        OrderItem(
            tenant_id=store.a.id,
            order_id=store.a_order.id,
            variant_id=store.a_shirt.variants[0].id,
            quantity=0,
            price_paise=100,
        ),
    )
