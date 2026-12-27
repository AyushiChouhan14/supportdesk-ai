import { ApiStatus } from "@/components/api-status"
import { AuthLinks } from "@/components/auth/auth-links"
import { ThemeToggle } from "@/components/theme-toggle"
import { Badge } from "@/components/ui/badge"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"

export default function Page() {
  return (
    <main className="mx-auto flex min-h-svh w-full max-w-3xl flex-col gap-6 p-4 sm:p-6">
      <header className="flex items-start justify-between gap-4">
        <div className="flex flex-col gap-2">
          <Badge variant="secondary">Drapeo demo</Badge>
          <h1 className="font-heading text-3xl font-medium tracking-tight">
            SupportDesk AI
          </h1>
          <p className="text-muted-foreground">
            AI customer support for orders, returns, and refunds. Customers chat
            in English, Hindi, or Hinglish. Agents handle tickets and approve
            refunds.
          </p>
          <AuthLinks />
        </div>
        <ThemeToggle />
      </header>

      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Stack</CardTitle>
            <CardDescription>Local services for this monorepo.</CardDescription>
          </CardHeader>
          <CardContent>
            <ul className="flex flex-col gap-2 text-muted-foreground">
              <li>Next.js frontend on port 3000</li>
              <li>FastAPI backend on port 8000</li>
              <li>PostgreSQL 16 with pgvector</li>
              <li>Redis for Celery document ingestion</li>
            </ul>
          </CardContent>
        </Card>
        <ApiStatus />
      </div>
    </main>
  )
}
