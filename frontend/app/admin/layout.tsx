import type { Metadata } from "next"

import { RoleGate } from "@/components/auth/role-gate"

export const metadata: Metadata = { title: "Admin · SupportDesk AI" }

export default function AdminLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return <RoleGate allow={["admin"]}>{children}</RoleGate>
}
