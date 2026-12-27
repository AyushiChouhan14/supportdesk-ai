import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import CurrentUser, CustomerUser, DbSession
from app.schemas.store import OrderDetail, OrderSummary, ProductDetail, ProductPage
from app.services import catalog, orders


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(tags=["store"], dependencies=[Depends(_no_store)])


@router.get("/products", response_model=ProductPage)
async def list_products(
    user: CurrentUser,
    session: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 24,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> ProductPage:
    return await catalog.list_products(session, user, limit=limit, offset=offset)


@router.get("/products/{product_id}", response_model=ProductDetail)
async def get_product(
    product_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> ProductDetail:
    return await catalog.get_product(session, user, product_id)


@router.get("/orders", response_model=list[OrderSummary])
async def list_my_orders(customer: CustomerUser, session: DbSession) -> list[OrderSummary]:
    return await orders.list_my_orders(session, customer)


@router.get("/orders/{order_id}", response_model=OrderDetail)
async def get_my_order(
    order_id: uuid.UUID, customer: CustomerUser, session: DbSession
) -> OrderDetail:
    return await orders.get_my_order(session, customer, order_id)
