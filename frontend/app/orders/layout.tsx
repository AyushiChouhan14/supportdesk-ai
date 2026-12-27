import type { Metadata } from "next"

import { RoleGate } from "@/components/auth/role-gate"

export const metadata: Metadata = { title: "My orders · SupportDesk AI" }

export default function OrdersLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return <RoleGate allow={["customer"]}>{children}</RoleGate>
}
