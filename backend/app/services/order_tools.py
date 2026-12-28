"""Order tools the LLM can call: list_my_orders, get_order_status, check_return_eligibility
and propose_return_or_exchange (which only offers the customer a Confirm button).

The model only supplies the arguments below, validated with Pydantic. Whose orders are
read (tenant and customer) comes from ToolContext, built from the verified token; the
argument models forbid extra fields, so a tenant_id or customer_id the model invents is
rejected, never used. Eligibility is decided by app.core.returns; the model explains it.
Every call is logged with its outcome, but never with message text or raw arguments.
"""

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.actions import ActionStatus, ActionType
from app.core.order_status import ORDER_NUMBER_PATTERN, OrderStatus
from app.core.returns import Reason, check_eligibility, last_return_date, store_date
from app.llm.providers import ToolCall
from app.models import ActionRequest, Order, OrderItem
from app.repositories import actions as actions_repo
from app.repositories import orders
from app.schemas.actions import StoredProposal
from app.services.ingestion import SessionFactory
from app.services.item_eligibility import decide_item

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS_PER_MESSAGE = 4
MAX_ARGUMENT_CHARS = 2000
LIST_DEFAULT = 5
LIST_MAX = 10

STATUS_LABELS = {
    OrderStatus.PLACED: "placed, not packed yet",
    OrderStatus.PACKED: "packed, waiting to ship",
    OrderStatus.SHIPPED: "shipped",
    OrderStatus.OUT_FOR_DELIVERY: "out for delivery",
    OrderStatus.DELIVERED: "delivered",
    OrderStatus.CANCELLED: "cancelled",
}
IN_TRANSIT = frozenset(
    {OrderStatus.PLACED, OrderStatus.PACKED, OrderStatus.SHIPPED, OrderStatus.OUT_FOR_DELIVERY}
)
# Orders carry no expected delivery date, so the model is told so instead of left to guess.
EXPECTED_DATE_UNKNOWN = (
    "No expected delivery date is recorded for this order. Say the date isn't available; "
    "don't estimate one."
)


@dataclass(frozen=True)
class ToolContext:
    """Who the tools act for. Always from the verified session, never from the model."""

    tenant_id: uuid.UUID
    customer_id: uuid.UUID
    conversation_id: uuid.UUID
    now: datetime


# --- Arguments ---------------------------------------------------------------------------


def _upper(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


OrderNumber = Annotated[
    str,
    BeforeValidator(_upper),
    StringConstraints(pattern=ORDER_NUMBER_PATTERN),
    Field(description="The order number, like DRP-10003."),
]


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ListMyOrdersArgs(ToolArguments):
    limit: int = Field(
        LIST_DEFAULT, ge=1, le=LIST_MAX, description="How many orders to return, newest first."
    )


class GetOrderStatusArgs(ToolArguments):
    order_number: OrderNumber


class CheckReturnEligibilityArgs(ToolArguments):
    order_number: OrderNumber
    item_number: int | None = Field(
        None,
        ge=1,
        le=50,
        description="Item position in the order (from get_order_status). Omit to check every item.",
    )
    request: Literal["return", "exchange"] = Field(
        "return", description="Whether the customer wants to return or exchange."
    )
    new_size: str | None = Field(
        None,
        pattern=r"^[A-Za-z0-9 ]{1,32}$",
        description="For an exchange: the size the customer wants, like M or 32.",
    )

    @model_validator(mode="after")
    def exchange_needs_item_and_size(self) -> "CheckReturnEligibilityArgs":
        if self.request == "exchange" and (self.item_number is None or self.new_size is None):
            raise ValueError("an exchange needs item_number and new_size")
        return self


class ProposeRequestArgs(ToolArguments):
    order_number: OrderNumber
    item_number: int = Field(
        ge=1, le=50, description="Item position in the order (from get_order_status)."
    )
    request: Literal["return", "exchange"] = Field(
        description="Whether the customer wants to return or exchange the item."
    )
    new_size: str | None = Field(
        None,
        pattern=r"^[A-Za-z0-9 ]{1,32}$",
        description="For an exchange: the size the customer wants, like M or 32.",
    )

    @model_validator(mode="after")
    def exchange_needs_size(self) -> "ProposeRequestArgs":
        if self.request == "exchange" and self.new_size is None:
            raise ValueError("an exchange needs new_size")
        if self.request == "return" and self.new_size is not None:
            raise ValueError("a return has no new_size")
        return self


# --- Results -----------------------------------------------------------------------------


def format_inr(paise: int) -> str:
    """₹ with Indian digit grouping: 123456789 paise -> ₹12,34,567.89."""
    rupees, rest = divmod(paise, 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = [head[max(0, i - 2) : i] for i in range(len(head), 0, -2)][::-1]
        digits = ",".join([*groups, tail])
    return f"₹{digits}" + (f".{rest:02d}" if rest else "")


def _day(moment: datetime | None) -> str | None:
    return store_date(moment).isoformat() if moment else None


def _item_line(item: OrderItem) -> str:
    variant = item.variant
    return f"{variant.product.name} ({variant.size}, {variant.colour}) x{item.quantity}"


def _expected_delivery(status: OrderStatus) -> dict[str, Any]:
    if status not in IN_TRANSIT:
        return {}
    return {"expected_delivery_on": None, "expected_delivery_note": EXPECTED_DATE_UNKNOWN}


def _order_brief(order: Order) -> dict[str, Any]:
    status = OrderStatus(order.status)
    return {
        "order_number": order.order_number,
        "status": status.value,
        "status_label": STATUS_LABELS[status],
        "placed_on": _day(order.placed_at),
        "delivered_on": _day(order.delivered_at),
        **_expected_delivery(status),
        "total": format_inr(order.total_paise),
        "items": [_item_line(item) for item in order.items],
    }


def request_explanation(request: ActionRequest) -> str:
    if request.status == ActionStatus.APPROVED:
        state = "approved"
    else:
        state = "pending (waiting for a support agent's decision)"
    return (
        f"This item already has a {request.type} request that is {state}, "
        "so a new one can't be made."
    )


def _existing_request(request: ActionRequest) -> dict[str, Any]:
    return {
        "type": request.type,
        "status": request.status,
        "requested_on": _day(request.requested_at),
        "decided_on": _day(request.decided_at),
    }


def _order_detail(order: Order, requests: dict[uuid.UUID, ActionRequest]) -> dict[str, Any]:
    status = OrderStatus(order.status)
    detail = {
        "order_number": order.order_number,
        "status": status.value,
        "status_label": STATUS_LABELS[status],
        "placed_on": _day(order.placed_at),
        "packed_on": _day(order.packed_at),
        "shipped_on": _day(order.shipped_at),
        "out_for_delivery_on": _day(order.out_for_delivery_at),
        "delivered_on": _day(order.delivered_at),
        "cancelled_on": _day(order.cancelled_at),
        **_expected_delivery(status),
        "total": format_inr(order.total_paise),
        "items": [
            {
                "item_number": number,
                "name": item.variant.product.name,
                "category": item.variant.product.category,
                "size": item.variant.size,
                "colour": item.variant.colour,
                "quantity": item.quantity,
                "price": format_inr(item.price_paise),
                # A pending or approved return or exchange of this item, if any.
                "request": (
                    {"type": requests[item.id].type, "status": requests[item.id].status}
                    if item.id in requests
                    else None
                ),
            }
            for number, item in enumerate(order.items, start=1)
        ],
    }
    if order.delivered_at is not None:
        detail["last_return_date"] = last_return_date(order.delivered_at).isoformat()
    return detail


def _error(code: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"error": code, "detail": detail, **extra}


ORDER_NOT_FOUND = _error("order_not_found", "No order with that number on this customer's account.")


# --- Tools -------------------------------------------------------------------------------


async def list_my_orders(
    session: AsyncSession, ctx: ToolContext, args: ListMyOrdersArgs
) -> dict[str, Any]:
    rows = await orders.list_for_customer(
        session, ctx.tenant_id, ctx.customer_id, limit=args.limit + 1
    )
    return {
        "orders": [_order_brief(order) for order in rows[: args.limit]],
        "more_orders": len(rows) > args.limit,
    }


async def get_order_status(
    session: AsyncSession, ctx: ToolContext, args: GetOrderStatusArgs
) -> dict[str, Any]:
    order = await orders.get_by_number_for_customer(
        session, ctx.tenant_id, ctx.customer_id, args.order_number
    )
    if order is None:
        return ORDER_NOT_FOUND
    requests = await actions_repo.active_for_items(
        session, ctx.tenant_id, [item.id for item in order.items]
    )
    return {"order": _order_detail(order, requests)}


async def check_return_eligibility(
    session: AsyncSession, ctx: ToolContext, args: CheckReturnEligibilityArgs
) -> dict[str, Any]:
    order = await orders.get_by_number_for_customer(
        session, ctx.tenant_id, ctx.customer_id, args.order_number
    )
    if order is None:
        return ORDER_NOT_FOUND
    numbered = list(enumerate(order.items, start=1))
    if args.item_number is not None:
        numbered = [(n, item) for n, item in numbered if n == args.item_number]
        if not numbered:
            return _error(
                "item_not_found",
                "That order has no item with this number.",
                item_count=len(order.items),
            )
    requests = await actions_repo.active_for_items(
        session, ctx.tenant_id, [item.id for _, item in numbered]
    )
    results = []
    for number, item in numbered:
        variant = item.variant
        stock_by_size: dict[str, int] | None = None
        if args.request == "exchange":
            siblings = await orders.variants_of_product(session, ctx.tenant_id, variant.product_id)
            stock_by_size = {v.size: v.stock for v in siblings if v.colour == variant.colour}
        decision = check_eligibility(
            kind=args.request,
            order_status=OrderStatus(order.status),
            delivered_at=order.delivered_at,
            category=variant.product.category,
            now=ctx.now,
            current_size=variant.size,
            new_size=args.new_size,
            stock_by_size=stock_by_size,
        )
        existing = requests.get(item.id)
        # One active request per item: a pending or approved one rules out a new one,
        # whatever the policy would say.
        result: dict[str, Any] = {
            "item_number": number,
            "name": variant.product.name,
            "category": variant.product.category,
            "size": variant.size,
            "eligible": decision.eligible and existing is None,
            "reason": Reason.ALREADY_REQUESTED.value if existing else decision.reason.value,
            "explanation": request_explanation(existing) if existing else decision.explanation,
            "existing_request": _existing_request(existing) if existing else None,
            "days_since_delivery": decision.days_since_delivery,
            "last_return_date": (
                decision.last_return_date.isoformat() if decision.last_return_date else None
            ),
        }
        if stock_by_size is not None:
            result["in_stock_sizes"] = [size for size, stock in stock_by_size.items() if stock > 0]
        results.append(result)
    return {
        "order_number": order.order_number,
        "request": args.request,
        "today": store_date(ctx.now).isoformat(),
        "results": results,
    }


# Kept out of what the model reads: _execute moves it onto the outcome.
PROPOSAL_KEY = "_proposal"
PROPOSAL_SHOWN = (
    "A Confirm button is now shown with your reply. Nothing is requested until the "
    "customer presses it; then a support agent approves or rejects the request."
)


async def propose_return_or_exchange(
    session: AsyncSession, ctx: ToolContext, args: ProposeRequestArgs
) -> dict[str, Any]:
    order = await orders.get_by_number_for_customer(
        session, ctx.tenant_id, ctx.customer_id, args.order_number
    )
    if order is None:
        return ORDER_NOT_FOUND
    if not 1 <= args.item_number <= len(order.items):
        return _error(
            "item_not_found",
            "That order has no item with this number.",
            item_count=len(order.items),
        )
    item = order.items[args.item_number - 1]
    variant = item.variant
    kind = ActionType(args.request)
    base: dict[str, Any] = {
        "order_number": order.order_number,
        "item_number": args.item_number,
        "name": variant.product.name,
        "size": variant.size,
        "request": kind.value,
    }
    active = await actions_repo.active_for_item(session, ctx.tenant_id, item.id)
    if active is not None:
        return base | {
            "proposed": False,
            "reason": Reason.ALREADY_REQUESTED.value,
            "explanation": request_explanation(active),
            "existing_request": _existing_request(active),
        }
    decision = await decide_item(
        session, ctx.tenant_id, order, item, kind=kind, new_size=args.new_size, now=ctx.now
    )
    eligibility = decision.eligibility
    if not eligibility.eligible:
        result = base | {
            "proposed": False,
            "reason": eligibility.reason.value,
            "explanation": eligibility.explanation,
        }
        if decision.in_stock_sizes is not None:
            result["in_stock_sizes"] = decision.in_stock_sizes
        return result
    assert eligibility.last_return_date is not None
    new_variant = decision.new_variant
    refund = item.price_paise * item.quantity if kind is ActionType.RETURN else None
    proposal = StoredProposal(
        type=kind,
        order_number=order.order_number,
        item_number=args.item_number,
        product_name=variant.product.name,
        size=variant.size,
        colour=variant.colour,
        quantity=item.quantity,
        new_size=new_variant.size if new_variant else None,
        refund_paise=refund,
        last_return_date=eligibility.last_return_date,
        order_item_id=item.id,
        new_variant_id=new_variant.id if new_variant else None,
    )
    return base | {
        "proposed": True,
        "new_size": proposal.new_size,
        "refund": format_inr(refund) if refund is not None else None,
        "explanation": PROPOSAL_SHOWN,
        PROPOSAL_KEY: proposal.model_dump(mode="json"),
    }


ToolFunction = Callable[[AsyncSession, ToolContext, Any], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[ToolArguments]
    run: ToolFunction

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.arguments.model_json_schema(),
            },
        }


TOOLS = {
    tool.name: tool
    for tool in (
        Tool(
            "list_my_orders",
            "List the customer's most recent orders, newest first, with status and items. "
            "Use it when they don't give an order number.",
            ListMyOrdersArgs,
            list_my_orders,
        ),
        Tool(
            "get_order_status",
            "Get one of the customer's orders by order number: status, dates (India time), "
            "numbered items and the last return date.",
            GetOrderStatusArgs,
            get_order_status,
        ),
        Tool(
            "check_return_eligibility",
            "Decide whether items in one of the customer's orders can be returned or "
            "exchanged under store policy. The decision is final; explain it, don't change it.",
            CheckReturnEligibilityArgs,
            check_return_eligibility,
        ),
        Tool(
            "propose_return_or_exchange",
            "When the customer clearly wants to go ahead with returning or exchanging one "
            "item, check it and, if allowed, show them a Confirm button. This does not "
            "create, approve or refund anything; the customer must press Confirm and a "
            "support agent decides.",
            ProposeRequestArgs,
            propose_return_or_exchange,
        ),
    )
}
TOOL_SPECS = [tool.spec() for tool in TOOLS.values()]


# --- Running a call ----------------------------------------------------------------------


@dataclass
class ToolOutcome:
    name: str
    status: str  # "ok", or what went wrong: invalid_arguments, order_not_found, ...
    result: dict[str, Any]
    arguments: dict[str, Any] | None = None
    order_numbers: list[str] = field(default_factory=list)
    # A return or exchange the customer may confirm (propose_return_or_exchange only).
    proposal: dict[str, Any] | None = None

    def content(self) -> str:
        """The result as the tool message the model reads."""
        return json.dumps(self.result, ensure_ascii=False)

    def record(self) -> dict[str, Any]:
        """What is kept on the assistant message: no results, only what was asked."""
        return {
            "name": self.name,
            "status": self.status,
            "arguments": self.arguments,
            "order_numbers": self.order_numbers,
        }


def _order_numbers(result: dict[str, Any]) -> list[str]:
    if "orders" in result:
        return [o["order_number"] for o in result["orders"]]
    if "order" in result:
        return [result["order"]["order_number"]]
    if "order_number" in result:
        return [result["order_number"]]
    return []


def _invalid(error: ValidationError) -> dict[str, Any]:
    # Field names and messages only; the model's input isn't echoed back or logged.
    problems = [
        {"field": ".".join(str(p) for p in e["loc"]) or "arguments", "problem": e["msg"]}
        for e in error.errors(include_input=False, include_url=False)
    ]
    return _error("invalid_arguments", "The arguments didn't match the tool.", problems=problems)


def limit_reached(call: ToolCall) -> ToolOutcome:
    return ToolOutcome(
        name=call.name if call.name in TOOLS else "unknown",
        status="limit_reached",
        result=_error(
            "limit_reached",
            f"At most {MAX_TOOL_CALLS_PER_MESSAGE} lookups per message. Answer with what you have.",
        ),
    )


async def _execute(
    call: ToolCall, ctx: ToolContext, session_factory: SessionFactory
) -> ToolOutcome:
    tool = TOOLS.get(call.name)
    if tool is None:
        known = ", ".join(TOOLS)
        return ToolOutcome(
            "unknown", "unknown_tool", _error("unknown_tool", f"Use one of: {known}.")
        )
    if len(call.arguments) > MAX_ARGUMENT_CHARS:
        return ToolOutcome(
            tool.name, "invalid_arguments", _error("invalid_arguments", "Arguments too long.")
        )
    try:
        raw = json.loads(call.arguments) if call.arguments.strip() else {}
        if not isinstance(raw, dict):
            raise ValueError("arguments must be a JSON object")
        args = tool.arguments.model_validate(raw)
    except ValidationError as exc:
        return ToolOutcome(tool.name, "invalid_arguments", _invalid(exc))
    except ValueError:
        return ToolOutcome(
            tool.name,
            "invalid_arguments",
            _error("invalid_arguments", "Arguments must be a JSON object."),
        )
    arguments = args.model_dump(mode="json")
    try:
        async with session_factory() as session:
            result = await tool.run(session, ctx, args)
    except Exception:
        logger.exception("tool failed", extra={"tool": tool.name})
        return ToolOutcome(
            tool.name, "failed", _error("lookup_failed", "The lookup failed."), arguments
        )
    proposal = result.pop(PROPOSAL_KEY, None)
    return ToolOutcome(
        tool.name, result.get("error", "ok"), result, arguments, _order_numbers(result), proposal
    )


async def run_tool(
    call: ToolCall, ctx: ToolContext, session_factory: SessionFactory, *, call_number: int
) -> ToolOutcome:
    started = time.monotonic()
    outcome = await _execute(call, ctx, session_factory)
    log_tool_call(ctx, outcome, call_number, int((time.monotonic() - started) * 1000))
    return outcome


def log_tool_call(ctx: ToolContext, outcome: ToolOutcome, call_number: int, ms: int) -> None:
    logger.info(
        "tool call",
        extra={
            "tenant_id": str(ctx.tenant_id),
            "customer_id": str(ctx.customer_id),
            "conversation_id": str(ctx.conversation_id),
            "tool": outcome.name,
            "call_number": call_number,
            "status": outcome.status,
            # Validated values only (order numbers, item numbers, sizes), never raw input.
            "arguments": outcome.arguments,
            "duration_ms": ms,
        },
    )
