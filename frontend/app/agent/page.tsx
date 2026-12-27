import { Greeting } from "@/components/auth/current-user"
import { EmptyState } from "@/components/state-views"

export default function AgentPage() {
  return (
    <>
      <Greeting title="Ticket queue" />
      <EmptyState
        title="No open tickets"
        description="Tickets that need a person, including refund approvals, will appear here."
      />
    </>
  )
}
