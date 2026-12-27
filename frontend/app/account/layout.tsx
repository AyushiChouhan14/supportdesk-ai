import type { Metadata } from "next"

import { RoleGate } from "@/components/auth/role-gate"

export const metadata: Metadata = { title: "My account · SupportDesk AI" }

export default function AccountLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return <RoleGate allow={["customer"]}>{children}</RoleGate>
}
