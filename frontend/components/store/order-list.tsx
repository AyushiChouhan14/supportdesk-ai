"use client"

import { useQuery } from "@tanstack/react-query"
import Link from "next/link"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { OrderStatusBadge } from "@/components/store/order-status-badge"
import { ProductImage } from "@/components/store/product-image"
import { buttonVariants } from "@/components/ui/button"
import { formatDate, formatPaise } from "@/lib/format"
import { orderListSchema, type OrderSummary } from "@/lib/schemas/store"

export function OrderList() {
  const user = useCurrentUser()
  const { request } = useAuth()
  const orders = useQuery({
    queryKey: ["tenant", user.tenant.id, "user", user.id, "orders"],
    queryFn: () => request("/orders", orderListSchema),
    retry: false,
  })

  if (orders.isPending) return <LoadingState label="Loading your orders…" />
  if (orders.isError) {
    return (
      <ErrorState
        title="Couldn't load your orders"
        message={orders.error.message}
        onRetry={() => void orders.refetch()}
      />
    )
  }
  if (orders.data.length === 0) {
    return (
      <EmptyState
        title="No orders yet"
        description="When you place an order, it will show up here with its delivery status."
      >
        <Link
          href="/products"
          className={buttonVariants({ variant: "outline" })}
        >
          Browse products
        </Link>
      </EmptyState>
    )
  }

  return (
    <ul className="flex flex-col gap-3">
      {orders.data.map((order) => (
        <li key={order.id}>
          <OrderRow order={order} />
        </li>
      ))}
    </ul>
  )
}

function OrderRow({ order }: { order: OrderSummary }) {
  const items = `${order.item_count} item${order.item_count === 1 ? "" : "s"}`
  return (
    <Link
      href={`/orders/${order.id}`}
      className="flex items-center gap-4 rounded-xl p-3 ring-1 ring-foreground/10 outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50"
    >
      <ProductImage
        url={order.preview_image_url}
        sizes="64px"
        className="w-16 shrink-0 rounded-md"
      />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">Order {order.order_number}</span>
          <OrderStatusBadge status={order.status} />
        </span>
        {order.preview_name ? (
          <span className="truncate text-sm">{order.preview_name}</span>
        ) : null}
        <span className="text-sm text-muted-foreground">
          {order.delivered_at
            ? `Delivered ${formatDate(order.delivered_at)}`
            : `Placed ${formatDate(order.placed_at)}`}{" "}
          · {items}
        </span>
      </div>
      <span className="shrink-0 font-medium">
        {formatPaise(order.total_paise)}
      </span>
    </Link>
  )
}
