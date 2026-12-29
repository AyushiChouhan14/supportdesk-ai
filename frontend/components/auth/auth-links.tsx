"use client"

import Link from "next/link"

import { useAuth } from "@/components/auth/auth-provider"
import { buttonVariants } from "@/components/ui/button"
import { usePublicConfig } from "@/hooks/use-public-config"
import { ROLE_HOME } from "@/lib/auth-api"

export function AuthLinks() {
  const { state } = useAuth()
  const config = usePublicConfig()

  if (state.status === "authenticated") {
    return (
      <Link
        href={ROLE_HOME[state.user.role]}
        className={buttonVariants({ size: "lg" })}
      >
        Go to dashboard
      </Link>
    )
  }
  return (
    <div
      className="flex flex-wrap gap-2"
      aria-busy={state.status === "loading"}
    >
      <Link href="/login" className={buttonVariants({ size: "lg" })}>
        Sign in
      </Link>
      {config.data?.customer_signup === false ? null : (
        <Link
          href="/signup"
          className={buttonVariants({ variant: "outline", size: "lg" })}
        >
          Create account
        </Link>
      )}
    </div>
  )
}
