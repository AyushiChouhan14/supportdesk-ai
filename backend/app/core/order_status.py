import re
from enum import StrEnum

# Store prefix and number, like DRP-10003.
ORDER_NUMBER = re.compile(r"\b[A-Za-z]{2,5}-\d{3,8}\b")
ORDER_NUMBER_PATTERN = r"^[A-Z]{2,5}-\d{3,8}$"


class OrderStatus(StrEnum):
    PLACED = "placed"
    PACKED = "packed"
    SHIPPED = "shipped"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


FULFILMENT_STEPS: tuple[OrderStatus, ...] = (
    OrderStatus.PLACED,
    OrderStatus.PACKED,
    OrderStatus.SHIPPED,
    OrderStatus.OUT_FOR_DELIVERY,
    OrderStatus.DELIVERED,
)
