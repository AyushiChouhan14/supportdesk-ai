import { BackLink } from "@/components/store/back-link"
import { ProductDetailView } from "@/components/store/product-detail"

export default async function ProductPage({
  params,
}: {
  params: Promise<{ id: string }>
}) {
  const { id } = await params
  return (
    <>
      <BackLink href="/products" label="All products" />
      <ProductDetailView productId={id} />
    </>
  )
}
