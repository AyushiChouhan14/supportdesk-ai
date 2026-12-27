import { Badge } from "@/components/ui/badge"
import { ORDER_STATUS_LABEL } from "@/lib/format"
import type { OrderStatus } from "@/lib/schemas/store"

const VARIANT: Record<OrderStatus, "default" | "secondary" | "destructive"> = {
  placed: "secondary",
  packed: "secondary",
  shipped: "secondary",
  out_for_delivery: "secondary",
  delivered: "default",
  cancelled: "destructive",
}

export function OrderStatusBadge({ status }: { status: OrderStatus }) {
  return <Badge variant={VARIANT[status]}>{ORDER_STATUS_LABEL[status]}</Badge>
}
