import Link from "next/link"

import { ThemeToggle } from "@/components/theme-toggle"

export default function AuthLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return (
    <main className="flex min-h-svh flex-col items-center justify-center gap-6 p-4 sm:p-6">
      <div className="flex w-full max-w-sm items-center justify-between">
        <Link
          href="/"
          className="font-heading text-lg font-medium tracking-tight"
        >
          SupportDesk AI
        </Link>
        <ThemeToggle />
      </div>
      <div className="w-full max-w-sm">{children}</div>
    </main>
  )
}
