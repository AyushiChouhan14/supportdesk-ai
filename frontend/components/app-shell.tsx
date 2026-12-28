"use client"

import { cn } from "cn"
import { LogOut } from "lucide-react"
import Link from "next/link"
import { usePathname, useRouter } from "next/navigation"
import { useState } from "react"

import { useAuth } from "@/components/auth/auth-provider"
import { ThemeToggle } from "@/components/theme-toggle"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { Role, User } from "@/lib/schemas/auth"

const NAV: Record<Role, { href: string; label: string }[]> = {
  customer: [
    { href: "/account", label: "My account" },
    { href: "/products", label: "Shop" },
    { href: "/orders", label: "My orders" },
    { href: "/support", label: "Support" },
  ],
  agent: [
    { href: "/agent", label: "Ticket queue" },
    { href: "/agent/requests", label: "Requests" },
    { href: "/products", label: "Products" },
  ],
  admin: [
    { href: "/admin", label: "Overview" },
    { href: "/admin/agents", label: "Agents" },
    { href: "/admin/documents", label: "Documents" },
    { href: "/admin/widget", label: "Widget" },
    { href: "/agent", label: "Ticket queue" },
    { href: "/agent/requests", label: "Requests" },
    { href: "/products", label: "Products" },
  ],
}

/** Section links stay highlighted on their detail pages, e.g. /orders/123. */
function isActive(pathname: string, href: string, hrefs: string[]) {
  if (pathname === href) return true
  return (
    pathname.startsWith(`${href}/`) &&
    !hrefs.some((other) => other !== href && pathname.startsWith(other))
  )
}

export function AppShell({
  user,
  children,
}: {
  user: User
  children: React.ReactNode
}) {
  const pathname = usePathname()
  const router = useRouter()
  const { signOut } = useAuth()
  const [signingOut, setSigningOut] = useState(false)

  async function handleSignOut() {
    setSigningOut(true)
    try {
      await signOut()
    } catch {
      // The local session is cleared even if the server call fails.
    }
    router.replace("/login")
  }

  return (
    <div className="flex min-h-svh flex-col">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 focus:rounded-lg focus:bg-background focus:px-3 focus:py-2 focus:ring-3 focus:ring-ring/50"
      >
        Skip to content
      </a>
      <header className="border-b">
        <div className="mx-auto flex w-full max-w-5xl items-center justify-between gap-2 px-4 py-2 sm:px-6">
          <div className="flex min-w-0 flex-col">
            <Link
              href="/"
              className="truncate font-heading font-medium tracking-tight"
            >
              SupportDesk AI
            </Link>
            <span className="truncate text-xs text-muted-foreground">
              {user.tenant.name}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <span className="hidden max-w-48 truncate text-sm text-muted-foreground sm:inline">
              {user.email}
            </span>
            <span className="hidden sm:inline">
              <Badge variant="secondary" className="capitalize">
                {user.role}
              </Badge>
            </span>
            <ThemeToggle />
            <Button
              variant="ghost"
              onClick={handleSignOut}
              disabled={signingOut}
            >
              <LogOut aria-hidden />
              <span className="sr-only sm:not-sr-only">
                {signingOut ? "Signing out…" : "Sign out"}
              </span>
            </Button>
          </div>
        </div>
        <nav
          aria-label="Main"
          className="mx-auto w-full max-w-5xl overflow-x-auto px-4 sm:px-6"
        >
          <ul className="flex gap-1 pb-2">
            {NAV[user.role].map((item, _, items) => {
              const active = isActive(
                pathname,
                item.href,
                items.map((other) => other.href)
              )
              return (
                <li key={item.href}>
                  <Link
                    href={item.href}
                    aria-current={active ? "page" : undefined}
                    className={cn(
                      "inline-flex h-8 items-center rounded-lg px-3 text-sm whitespace-nowrap outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                      active
                        ? "bg-primary/10 font-medium text-primary"
                        : "text-muted-foreground hover:bg-muted hover:text-foreground"
                    )}
                  >
                    {item.label}
                  </Link>
                </li>
              )
            })}
          </ul>
        </nav>
      </header>
      <main
        id="main"
        className="mx-auto flex w-full max-w-5xl flex-1 flex-col gap-6 p-4 sm:p-6"
      >
        {children}
      </main>
    </div>
  )
}
