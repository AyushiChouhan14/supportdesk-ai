import { cn } from "cn"
import Image from "next/image"

import { productImageSrc } from "@/lib/format"

/** Placeholder art is decorative; the product name is always shown next to it. */
export function ProductImage({
  url,
  sizes,
  className,
}: {
  url: string | null
  sizes: string
  className?: string
}) {
  return (
    <div
      className={cn(
        "relative aspect-4/5 overflow-hidden rounded-lg bg-muted",
        className
      )}
    >
      <Image
        src={productImageSrc(url)}
        alt=""
        fill
        sizes={sizes}
        className="object-cover"
      />
    </div>
  )
}
