import Link from "next/link"

export default function NotFound() {
  return (
    <main className="mx-auto flex min-h-svh w-full max-w-3xl flex-col items-start justify-center gap-4 p-6">
      <h1 className="font-heading text-2xl font-medium">Page not found</h1>
      <p className="text-muted-foreground">There is nothing at this address.</p>
      <Link className="text-primary underline underline-offset-4" href="/">
        Back to home
      </Link>
    </main>
  )
}
