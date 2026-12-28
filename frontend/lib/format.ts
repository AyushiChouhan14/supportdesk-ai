import type { OrderStatus } from "@/lib/schemas/store"

const rupees = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 0,
})
const rupeesWithPaise = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  minimumFractionDigits: 2,
})

/** Money arrives as integer paise; only convert to rupees for display. */
export function formatPaise(paise: number): string {
  return paise % 100 === 0
    ? rupees.format(paise / 100)
    : rupeesWithPaise.format(paise / 100)
}

const dateFormat = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium" })
const dateTimeFormat = new Intl.DateTimeFormat("en-IN", {
  dateStyle: "medium",
  timeStyle: "short",
})

/** API times are UTC ISO strings; show them in the viewer's time zone. */
export function formatDate(iso: string): string {
  return dateFormat.format(new Date(iso))
}

export function formatDateTime(iso: string): string {
  return dateTimeFormat.format(new Date(iso))
}

/** A calendar date (YYYY-MM-DD) in store time; shown as written, not shifted by the browser. */
export function formatDay(day: string): string {
  const [year, month, date] = day.split("-").map(Number)
  return new Date(Date.UTC(year, month - 1, date)).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  })
}

export const ORDER_STATUS_LABEL: Record<OrderStatus, string> = {
  placed: "Order placed",
  packed: "Packed",
  shipped: "Shipped",
  out_for_delivery: "Out for delivery",
  delivered: "Delivered",
  cancelled: "Cancelled",
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function titleCase(value: string): string {
  return value.charAt(0).toUpperCase() + value.slice(1)
}

const PLACEHOLDER_IMAGE = "/products/placeholder.svg"

/** Only serve bundled placeholder images; anything else falls back to the generic one. */
export function productImageSrc(url: string | null): string {
  return url && /^\/products\/[a-z0-9-]+\.svg$/.test(url)
    ? url
    : PLACEHOLDER_IMAGE
}
