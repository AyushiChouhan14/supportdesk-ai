import { OrderList } from "@/components/store/order-list"

export default function OrdersPage() {
  return (
    <>
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-2xl font-medium tracking-tight">
          My orders
        </h1>
        <p className="text-muted-foreground">
          Newest first. Open an order to see its items and delivery status.
        </p>
      </div>
      <OrderList />
    </>
  )
}
