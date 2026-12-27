import { ChatThread } from "@/components/chat/chat-thread"
import { BackLink } from "@/components/store/back-link"

export default async function ConversationPage({
  params,
}: {
  params: Promise<{ id: string }>
}) {
  const { id } = await params
  return (
    <>
      <BackLink href="/support" label="All conversations" />
      <ChatThread conversationId={id} />
    </>
  )
}
