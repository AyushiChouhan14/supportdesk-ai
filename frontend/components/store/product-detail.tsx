"use client"

import { useQuery } from "@tanstack/react-query"
import { cn } from "cn"
import Link from "next/link"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { ProductImage } from "@/components/store/product-image"
import { buttonVariants } from "@/components/ui/button"
import { isApiError } from "@/lib/auth-api"
import { formatPaise, titleCase } from "@/lib/format"
import { productDetailSchema, type Variant } from "@/lib/schemas/store"

const LOW_STOCK = 3

export function ProductDetailView({ productId }: { productId: string }) {
  const user = useCurrentUser()
  const { request } = useAuth()
  const product = useQuery({
    queryKey: ["tenant", user.tenant.id, "products", productId],
    queryFn: () =>
      request(
        `/products/${encodeURIComponent(productId)}`,
        productDetailSchema
      ),
    retry: false,
  })

  if (product.isPending) return <LoadingState label="Loading product…" />
  if (product.isError) {
    if (isApiError(product.error, 404) || isApiError(product.error, 422)) {
      return (
        <>
          <h1 className="font-heading text-2xl font-medium tracking-tight">
            Product not found
          </h1>
          <EmptyState
            title="We couldn't find this product"
            description="It may have been removed, or the link is wrong."
          >
            <Link
              href="/products"
              className={buttonVariants({ variant: "outline" })}
            >
              Browse all products
            </Link>
          </EmptyState>
        </>
      )
    }
    return (
      <ErrorState
        title="Couldn't load this product"
        message={product.error.message}
        onRetry={() => void product.refetch()}
      />
    )
  }

  const data = product.data
  const byColour = groupByColour(data.variants)

  return (
    <article className="grid gap-6 md:grid-cols-2">
      <ProductImage
        url={data.image_url}
        sizes="(min-width: 768px) 480px, 100vw"
        className="w-full max-w-md"
      />
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-1">
          <p className="text-sm text-muted-foreground">
            {titleCase(data.category)}
          </p>
          <h1 className="font-heading text-2xl font-medium tracking-tight">
            {data.name}
          </h1>
          <p className="text-xl font-medium">{formatPaise(data.price_paise)}</p>
          <p
            className={cn(
              "text-sm",
              data.in_stock ? "text-muted-foreground" : "text-destructive"
            )}
          >
            {data.in_stock ? "In stock" : "Out of stock in every size"}
          </p>
        </div>
        {data.description ? (
          <p className="text-muted-foreground">{data.description}</p>
        ) : null}

        <section aria-labelledby="sizes-title" className="flex flex-col gap-4">
          <h2 id="sizes-title" className="font-heading font-medium">
            Sizes and availability
          </h2>
          {byColour.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              No sizes are listed for this product.
            </p>
          ) : (
            byColour.map(([colour, variants]) => (
              <div key={colour} className="flex flex-col gap-2">
                <h3 className="text-sm font-medium">{colour}</h3>
                <ul className="flex flex-wrap gap-2">
                  {variants.map((variant) => (
                    <SizeChip key={variant.id} variant={variant} />
                  ))}
                </ul>
              </div>
            ))
          )}
        </section>
        <p className="text-sm text-muted-foreground">
          Ordering isn&apos;t available in this demo.
          {user.role === "customer" ? (
            <>
              {" "}
              <Link
                href="/orders"
                className="rounded-sm text-primary underline-offset-4 outline-none hover:underline focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                See your orders
              </Link>
            </>
          ) : null}
        </p>
      </div>
    </article>
  )
}

function SizeChip({ variant }: { variant: Variant }) {
  const soldOut = variant.stock === 0
  const note = soldOut
    ? "Sold out"
    : variant.stock <= LOW_STOCK
      ? `Only ${variant.stock} left`
      : "In stock"
  return (
    <li
      className={cn(
        "flex min-w-16 flex-col items-center rounded-lg border px-3 py-2",
        soldOut && "border-dashed text-muted-foreground"
      )}
    >
      <span className={cn("font-medium", soldOut && "line-through")}>
        {variant.size}
      </span>
      <span
        className={cn(
          "text-xs",
          !soldOut && variant.stock <= LOW_STOCK
            ? "text-primary"
            : "text-muted-foreground"
        )}
      >
        {note}
      </span>
    </li>
  )
}

function groupByColour(variants: Variant[]): [string, Variant[]][] {
  const groups = new Map<string, Variant[]>()
  for (const variant of variants) {
    groups.set(variant.colour, [...(groups.get(variant.colour) ?? []), variant])
  }
  return [...groups.entries()]
}
