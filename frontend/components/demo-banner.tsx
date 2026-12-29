"use client"

import { TriangleAlertIcon } from "lucide-react"
import { usePathname } from "next/navigation"

import { usePublicConfig } from "@/hooks/use-public-config"

export function DemoBanner() {
  const pathname = usePathname()
  const config = usePublicConfig()
  // The widget runs in a small frame on the store's own site.
  if (!config.data?.demo_mode || pathname.startsWith("/widget/")) return null
  return (
    <aside
      aria-label="Demo notice"
      className="flex items-center justify-center gap-2 border-b bg-primary/10 px-4 py-2 text-center text-sm text-foreground"
    >
      <TriangleAlertIcon aria-hidden className="size-4 shrink-0 text-primary" />
      <p>
        This is a demo. Don&apos;t enter real names, addresses, phone numbers or
        payment details. Everything is reset every night.
      </p>
    </aside>
  )
}
