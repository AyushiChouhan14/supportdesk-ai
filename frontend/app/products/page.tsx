import { ProductGrid } from "@/components/store/product-grid"

type SearchParams = Promise<Record<string, string | string[] | undefined>>

function parsePage(value: string | string[] | undefined): number {
  const page = Number(Array.isArray(value) ? value[0] : value)
  return Number.isInteger(page) && page >= 1 && page <= 10_000 ? page : 1
}

export default async function ProductsPage({
  searchParams,
}: {
  searchParams: SearchParams
}) {
  const page = parsePage((await searchParams).page)
  return (
    <>
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-2xl font-medium tracking-tight">
          Shop
        </h1>
        <p className="text-muted-foreground">
          Browse the catalogue and check which sizes are in stock.
        </p>
      </div>
      <ProductGrid page={page} />
    </>
  )
}
