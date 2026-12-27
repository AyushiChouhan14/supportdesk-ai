import uuid
from datetime import datetime

from pydantic import BaseModel

from app.core.order_status import OrderStatus


class VariantOut(BaseModel):
    id: uuid.UUID
    size: str
    colour: str
    stock: int


class ProductSummary(BaseModel):
    id: uuid.UUID
    sku: str
    name: str
    category: str
    price_paise: int
    image_url: str | None
    in_stock: bool


class ProductDetail(ProductSummary):
    description: str
    variants: list[VariantOut]


class ProductPage(BaseModel):
    items: list[ProductSummary]
    total: int
    limit: int
    offset: int


class OrderItemOut(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    category: str
    image_url: str | None
    size: str
    colour: str
    quantity: int
    price_paise: int
    line_total_paise: int


class TimelineStep(BaseModel):
    status: OrderStatus
    reached: bool
    at: datetime | None


class OrderSummary(BaseModel):
    id: uuid.UUID
    order_number: str
    status: OrderStatus
    total_paise: int
    placed_at: datetime
    delivered_at: datetime | None
    item_count: int
    preview_name: str | None
    preview_image_url: str | None


class OrderDetail(BaseModel):
    id: uuid.UUID
    order_number: str
    status: OrderStatus
    total_paise: int
    placed_at: datetime
    delivered_at: datetime | None
    cancelled_at: datetime | None
    items: list[OrderItemOut]
    timeline: list[TimelineStep]
