"use client"

import { useQuery } from "@tanstack/react-query"
import { cn } from "cn"
import Link from "next/link"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { ProductImage } from "@/components/store/product-image"
import { Badge } from "@/components/ui/badge"
import { buttonVariants } from "@/components/ui/button"
import { formatPaise, titleCase } from "@/lib/format"
import { productPageSchema, type ProductSummary } from "@/lib/schemas/store"

export const PRODUCTS_PAGE_SIZE = 24

export function ProductGrid({ page }: { page: number }) {
  const user = useCurrentUser()
  const { request } = useAuth()
  const offset = (page - 1) * PRODUCTS_PAGE_SIZE

  const products = useQuery({
    queryKey: ["tenant", user.tenant.id, "products", { page }],
    queryFn: () =>
      request(
        `/products?limit=${PRODUCTS_PAGE_SIZE}&offset=${offset}`,
        productPageSchema
      ),
    retry: false,
  })

  if (products.isPending) return <LoadingState label="Loading products…" />
  if (products.isError) {
    return (
      <ErrorState
        title="Couldn't load products"
        message={products.error.message}
        onRetry={() => void products.refetch()}
      />
    )
  }

  const { items, total } = products.data
  const pageCount = Math.max(1, Math.ceil(total / PRODUCTS_PAGE_SIZE))

  if (items.length === 0) {
    return total === 0 ? (
      <EmptyState
        title="No products yet"
        description="This store hasn't added anything to its catalogue."
      />
    ) : (
      <EmptyState
        title="Nothing on this page"
        description={`The catalogue has ${pageCount} page${pageCount === 1 ? "" : "s"}.`}
      >
        <Link
          href="/products"
          className={buttonVariants({ variant: "outline" })}
        >
          Go to the first page
        </Link>
      </EmptyState>
    )
  }

  return (
    <div className="flex flex-col gap-6">
      <p className="text-sm text-muted-foreground" aria-live="polite">
        Showing {offset + 1}–{offset + items.length} of {total} products
      </p>
      <ul className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
        {items.map((product) => (
          <li key={product.id}>
            <ProductCard product={product} />
          </li>
        ))}
      </ul>
      {pageCount > 1 ? <Pagination page={page} pageCount={pageCount} /> : null}
    </div>
  )
}

function ProductCard({ product }: { product: ProductSummary }) {
  return (
    <Link
      href={`/products/${product.id}`}
      className="group flex flex-col gap-2 rounded-lg outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
    >
      <ProductImage
        url={product.image_url}
        sizes="(min-width: 1024px) 240px, (min-width: 640px) 33vw, 50vw"
        className={cn(!product.in_stock && "opacity-60")}
      />
      <div className="flex flex-col gap-1">
        <span className="line-clamp-2 font-medium group-hover:underline">
          {product.name}
        </span>
        <span className="text-xs text-muted-foreground">
          {titleCase(product.category)}
        </span>
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">
            {formatPaise(product.price_paise)}
          </span>
          {product.in_stock ? null : (
            <Badge variant="secondary">Out of stock</Badge>
          )}
        </span>
      </div>
    </Link>
  )
}

function Pagination({ page, pageCount }: { page: number; pageCount: number }) {
  const link = buttonVariants({ variant: "outline" })
  const disabled = cn(link, "pointer-events-none opacity-50")
  return (
    <nav
      aria-label="Product pages"
      className="flex items-center justify-between gap-2"
    >
      {page > 1 ? (
        <Link href={`/products?page=${page - 1}`} className={link}>
          Previous
        </Link>
      ) : (
        <span aria-disabled="true" className={disabled}>
          Previous
        </span>
      )}
      <span className="text-sm text-muted-foreground">
        Page {page} of {pageCount}
      </span>
      {page < pageCount ? (
        <Link href={`/products?page=${page + 1}`} className={link}>
          Next
        </Link>
      ) : (
        <span aria-disabled="true" className={disabled}>
          Next
        </span>
      )}
    </nav>
  )
}
