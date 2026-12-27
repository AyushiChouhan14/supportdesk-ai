import type { Metadata } from "next"

import { RoleGate } from "@/components/auth/role-gate"

export const metadata: Metadata = { title: "Shop · SupportDesk AI" }

export default function ProductsLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return <RoleGate allow={["customer", "agent", "admin"]}>{children}</RoleGate>
}
