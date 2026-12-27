"use client"

import { Button } from "@/components/ui/button"

export default function Error({
  reset,
}: {
  error: Error & { digest?: string }
  reset: () => void
}) {
  return (
    <main className="mx-auto flex min-h-svh w-full max-w-3xl flex-col items-start justify-center gap-4 p-6">
      <div role="alert" className="flex flex-col gap-2">
        <h1 className="font-heading text-2xl font-medium">
          Something went wrong
        </h1>
        <p className="text-muted-foreground">
          This page failed to load. Please try again.
        </p>
      </div>
      <Button onClick={reset}>Try again</Button>
    </main>
  )
}
