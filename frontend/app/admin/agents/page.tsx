import { AgentsManager } from "@/components/admin/agents-manager"

export default function AgentsPage() {
  return (
    <>
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-2xl font-medium tracking-tight">
          Agents
        </h1>
        <p className="text-muted-foreground">
          Agents answer escalated chats and approve refunds. Only admins can add
          them.
        </p>
      </div>
      <AgentsManager />
    </>
  )
}
