import type { Metadata } from "next"

import { RoleGate } from "@/components/auth/role-gate"

export const metadata: Metadata = { title: "Ticket queue · SupportDesk AI" }

export default function AgentLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return <RoleGate allow={["agent", "admin"]}>{children}</RoleGate>
}
