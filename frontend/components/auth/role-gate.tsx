"use client"

import Link from "next/link"
import { usePathname, useRouter } from "next/navigation"
import { useEffect } from "react"

import { AppShell } from "@/components/app-shell"
import { useAuth } from "@/components/auth/auth-provider"
import { ErrorState, LoadingState } from "@/components/state-views"
import { buttonVariants } from "@/components/ui/button"
import { ROLE_HOME } from "@/lib/auth-api"
import type { Role } from "@/lib/schemas/auth"

function CenteredPanel({ children }: { children: React.ReactNode }) {
  return (
    <main className="mx-auto flex min-h-svh w-full max-w-md flex-col justify-center p-4">
      {children}
    </main>
  )
}

/**
 * Client-side gate for role layouts. It only decides what to render; the API enforces
 * every permission again on the server.
 */
export function RoleGate({
  allow,
  children,
}: {
  allow: Role[]
  children: React.ReactNode
}) {
  const { state, retry } = useAuth()
  const router = useRouter()
  const pathname = usePathname()

  useEffect(() => {
    if (state.status === "anonymous") {
      router.replace(`/login?next=${encodeURIComponent(pathname)}`)
    }
  }, [state.status, pathname, router])

  if (state.status === "loading") {
    return (
      <CenteredPanel>
        <LoadingState label="Checking your session…" />
      </CenteredPanel>
    )
  }
  if (state.status === "error") {
    return (
      <CenteredPanel>
        <ErrorState
          title="We couldn't check your session"
          message="The server may be unavailable. Check your connection and try again."
          onRetry={() => void retry()}
        />
      </CenteredPanel>
    )
  }
  if (state.status === "anonymous") {
    return (
      <CenteredPanel>
        <LoadingState label="Redirecting to sign in…" />
      </CenteredPanel>
    )
  }
  if (!allow.includes(state.user.role)) {
    return (
      <AppShell user={state.user}>
        <section role="alert" className="flex flex-col items-start gap-4 py-8">
          <h1 className="font-heading text-2xl font-medium">
            You don&apos;t have access to this page
          </h1>
          <p className="text-muted-foreground">
            This area is for {allow.join(" or ")} accounts. You are signed in as{" "}
            {state.user.role}.
          </p>
          <Link
            href={ROLE_HOME[state.user.role]}
            className={buttonVariants({ variant: "outline" })}
          >
            Go to your home page
          </Link>
        </section>
      </AppShell>
    )
  }
  return <AppShell user={state.user}>{children}</AppShell>
}
