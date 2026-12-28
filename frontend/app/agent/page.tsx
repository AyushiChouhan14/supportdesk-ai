import { TicketInbox } from "@/components/agent/ticket-inbox"
import { Greeting } from "@/components/auth/current-user"
import { parseInboxFilters } from "@/lib/schemas/tickets"

type SearchParams = Promise<Record<string, string | string[] | undefined>>

export default async function AgentPage({
  searchParams,
}: {
  searchParams: SearchParams
}) {
  const filters = parseInboxFilters(await searchParams)
  return (
    <>
      <Greeting title="Ticket queue" />
      <TicketInbox filters={filters} />
    </>
  )
}
