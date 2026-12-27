export default function Loading() {
  return (
    <main
      aria-busy="true"
      className="mx-auto flex min-h-svh w-full max-w-3xl items-center justify-center p-6"
    >
      <p className="text-muted-foreground">Loading…</p>
    </main>
  )
}
