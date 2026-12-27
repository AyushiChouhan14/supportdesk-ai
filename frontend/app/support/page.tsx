import { ConversationList } from "@/components/chat/conversation-list"

export default function SupportPage() {
  return (
    <>
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-2xl font-medium tracking-tight">
          Support
        </h1>
        <p className="text-muted-foreground">
          Ask our assistant about returns, refunds, shipping and sizes. You can
          ask for a person at any time it can&apos;t help.
        </p>
      </div>
      <ConversationList />
    </>
  )
}
