import type { Metadata } from "next"

import { RoleGate } from "@/components/auth/role-gate"

export const metadata: Metadata = { title: "Support · SupportDesk AI" }

export default function SupportLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return <RoleGate allow={["customer"]}>{children}</RoleGate>
}
