import { TicketWorkspace } from "@/components/agent/ticket-workspace"
import { BackLink } from "@/components/store/back-link"

export default async function TicketPage({
  params,
}: {
  params: Promise<{ id: string }>
}) {
  const { id } = await params
  return (
    <>
      <BackLink href="/agent" label="Ticket queue" />
      <TicketWorkspace ticketId={id} />
    </>
  )
}
