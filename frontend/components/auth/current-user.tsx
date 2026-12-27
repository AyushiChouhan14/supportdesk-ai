"use client"

import { useAuth } from "@/components/auth/auth-provider"
import type { User } from "@/lib/schemas/auth"

/** For pages rendered inside a RoleGate, which guarantees a signed-in user. */
export function useCurrentUser(): User {
  const { state } = useAuth()
  if (state.status !== "authenticated") {
    throw new Error("useCurrentUser must be used inside a RoleGate")
  }
  return state.user
}

export function Greeting({ title }: { title: string }) {
  const user = useCurrentUser()
  return (
    <div className="flex flex-col gap-1">
      <h1 className="font-heading text-2xl font-medium tracking-tight">
        {title}
      </h1>
      <p className="text-muted-foreground">
        Signed in as {user.email} at {user.tenant.name}.
      </p>
    </div>
  )
}
