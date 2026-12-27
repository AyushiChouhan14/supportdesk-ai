"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ChevronRight, MessageSquarePlus } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { conversationsKey } from "@/components/chat/use-chat-thread"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { formatDateTime } from "@/lib/format"
import { conversationListSchema, conversationSchema } from "@/lib/schemas/chat"

/** Starts a chat, or reuses the customer's latest empty one. */
export function useStartConversation() {
  const user = useCurrentUser()
  const { request } = useAuth()
  const queryClient = useQueryClient()
  return async () => {
    const conversation = await request("/conversations", conversationSchema, {
      method: "POST",
    })
    void queryClient.invalidateQueries({
      queryKey: conversationsKey(user),
      exact: true,
    })
    return conversation
  }
}

export function ConversationList() {
  const user = useCurrentUser()
  const { request } = useAuth()
  const router = useRouter()
  const start = useStartConversation()
  const conversations = useQuery({
    queryKey: conversationsKey(user),
    queryFn: () => request("/conversations", conversationListSchema),
    retry: false,
  })
  const create = useMutation({
    mutationFn: start,
    onSuccess: (conversation) => router.push(`/support/${conversation.id}`),
  })

  const newChat = (
    <Button disabled={create.isPending} onClick={() => create.mutate()}>
      <MessageSquarePlus aria-hidden />
      {create.isPending ? "Starting…" : "New chat"}
    </Button>
  )

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col items-start gap-2">
        {newChat}
        {create.isError ? (
          <p role="alert" className="text-sm text-destructive">
            {create.error.message || "Couldn't start a chat. Please try again."}
          </p>
        ) : null}
      </div>

      {conversations.isPending ? (
        <LoadingState label="Loading your conversations…" />
      ) : conversations.isError ? (
        <ErrorState
          title="Couldn't load your conversations"
          message={conversations.error.message}
          onRetry={() => void conversations.refetch()}
        />
      ) : conversations.data.length === 0 ? (
        <EmptyState
          title="No conversations yet"
          description="Ask about returns, refunds, shipping or sizes. You'll get an answer with the policy it comes from."
        />
      ) : (
        <ul className="flex flex-col divide-y rounded-xl ring-1 ring-foreground/10">
          {conversations.data.map((conversation) => (
            <li key={conversation.id}>
              <Link
                href={`/support/${conversation.id}`}
                className="flex items-center gap-3 p-4 outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                <span className="flex min-w-0 flex-1 flex-col gap-1">
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="truncate font-medium">
                      {conversation.title ?? "New conversation"}
                    </span>
                    {conversation.status === "handoff_requested" ? (
                      <Badge variant="secondary">Person requested</Badge>
                    ) : null}
                  </span>
                  <span className="text-sm text-muted-foreground">
                    Updated{" "}
                    <time dateTime={conversation.updated_at}>
                      {formatDateTime(conversation.updated_at)}
                    </time>
                  </span>
                </span>
                <ChevronRight
                  className="size-4 shrink-0 text-muted-foreground"
                  aria-hidden
                />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
