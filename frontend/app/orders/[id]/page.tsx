import { BackLink } from "@/components/store/back-link"
import { OrderDetailView } from "@/components/store/order-detail"

export default async function OrderPage({
  params,
}: {
  params: Promise<{ id: string }>
}) {
  const { id } = await params
  return (
    <>
      <BackLink href="/orders" label="All orders" />
      <OrderDetailView orderId={id} />
    </>
  )
}
