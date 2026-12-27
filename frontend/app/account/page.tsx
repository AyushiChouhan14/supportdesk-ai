import { Greeting } from "@/components/auth/current-user"
import { EmptyState } from "@/components/state-views"

export default function AccountPage() {
  return (
    <>
      <Greeting title="My account" />
      <section
        aria-labelledby="conversations-title"
        className="flex flex-col gap-4"
      >
        <h2
          id="conversations-title"
          className="font-heading text-lg font-medium"
        >
          Orders and support
        </h2>
        <EmptyState
          title="Nothing here yet"
          description="Your orders, support conversations and tickets will appear here."
        />
      </section>
    </>
  )
}
