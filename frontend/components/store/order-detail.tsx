"use client"

import { useQuery } from "@tanstack/react-query"
import Link from "next/link"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { OrderStatusBadge } from "@/components/store/order-status-badge"
import { OrderTimeline } from "@/components/store/order-timeline"
import { ProductImage } from "@/components/store/product-image"
import { buttonVariants } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { isApiError } from "@/lib/auth-api"
import { formatDate, formatPaise } from "@/lib/format"
import { orderDetailSchema } from "@/lib/schemas/store"

export function OrderDetailView({ orderId }: { orderId: string }) {
  const user = useCurrentUser()
  const { request } = useAuth()
  const order = useQuery({
    queryKey: ["tenant", user.tenant.id, "user", user.id, "orders", orderId],
    queryFn: () =>
      request(`/orders/${encodeURIComponent(orderId)}`, orderDetailSchema),
    retry: false,
  })

  if (order.isPending) return <LoadingState label="Loading order…" />
  if (order.isError) {
    if (isApiError(order.error, 404) || isApiError(order.error, 422)) {
      return (
        <>
          <h1 className="font-heading text-2xl font-medium tracking-tight">
            Order not found
          </h1>
          <EmptyState
            title="We couldn't find this order"
            description="Check the link, or pick the order from your list."
          >
            <Link
              href="/orders"
              className={buttonVariants({ variant: "outline" })}
            >
              Back to my orders
            </Link>
          </EmptyState>
        </>
      )
    }
    return (
      <ErrorState
        title="Couldn't load this order"
        message={order.error.message}
        onRetry={() => void order.refetch()}
      />
    )
  }

  const data = order.data
  return (
    <>
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="font-heading text-2xl font-medium tracking-tight">
            Order {data.order_number}
          </h1>
          <OrderStatusBadge status={data.status} />
        </div>
        <p className="text-muted-foreground">
          Placed on{" "}
          <time dateTime={data.placed_at}>{formatDate(data.placed_at)}</time>
        </p>
      </div>

      <div className="grid items-start gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,20rem)]">
        <Card role="region" aria-labelledby="items-title">
          <CardHeader>
            <CardTitle id="items-title">Items</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            <ul className="flex flex-col divide-y">
              {data.items.map((item) => (
                <li key={item.id} className="flex gap-3 py-3 first:pt-0">
                  <ProductImage
                    url={item.image_url}
                    sizes="64px"
                    className="w-16 shrink-0 rounded-md"
                  />
                  <div className="flex min-w-0 flex-1 flex-col gap-1">
                    <Link
                      href={`/products/${item.product_id}`}
                      className="rounded-sm font-medium outline-none hover:underline focus-visible:ring-3 focus-visible:ring-ring/50"
                    >
                      {item.product_name}
                    </Link>
                    <span className="text-sm text-muted-foreground">
                      Size {item.size} · {item.colour} · Qty {item.quantity}
                    </span>
                    {item.quantity > 1 ? (
                      <span className="text-xs text-muted-foreground">
                        {formatPaise(item.price_paise)} each
                      </span>
                    ) : null}
                  </div>
                  <span className="shrink-0 font-medium">
                    {formatPaise(item.line_total_paise)}
                  </span>
                </li>
              ))}
            </ul>
            <div className="flex items-center justify-between border-t pt-3">
              <span className="font-medium">Order total</span>
              <span className="text-lg font-medium">
                {formatPaise(data.total_paise)}
              </span>
            </div>
          </CardContent>
        </Card>

        <Card role="region" aria-labelledby="status-title">
          <CardHeader>
            <CardTitle id="status-title">Status</CardTitle>
          </CardHeader>
          <CardContent>
            <OrderTimeline status={data.status} steps={data.timeline} />
          </CardContent>
        </Card>
      </div>
    </>
  )
}
