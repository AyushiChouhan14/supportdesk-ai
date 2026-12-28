"use client"

import { useMutation } from "@tanstack/react-query"
import { MessageSquarePlus, UserRound, X } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { useEffect, useRef, useState } from "react"

import {
  AgentMessage,
  AssistantMessage,
  CustomerMessage,
} from "@/components/chat/chat-message"
import { Composer, type ComposerHandle } from "@/components/chat/composer"
import { useStartConversation } from "@/components/chat/conversation-list"
import {
  useChatThread,
  useCustomerChatClient,
  type ChatClient,
} from "@/components/chat/use-chat-thread"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { Badge } from "@/components/ui/badge"
import { Button, buttonVariants } from "@/components/ui/button"
import { isApiError } from "@/lib/auth-api"
import type { ChatMessage } from "@/lib/schemas/chat"

const STARTERS = [
  "How many days do I have to return an item?",
  "refund kab tak milega?",
  "Is shipping free?",
  "क्या मैं इनरवियर वापस कर सकती हूँ?",
]

export function ChatThread({ conversationId }: { conversationId: string }) {
  const client = useCustomerChatClient()
  return <ChatView conversationId={conversationId} client={client} />
}

type ChatViewProps = {
  conversationId: string
  client: ChatClient
  /** "widget": inside the embedded widget, which has its own header and no app links. */
  variant?: "page" | "widget"
  /** Widget only: a fresh conversation, offered when this one can't be opened. */
  onNewChat?: () => void
  /** Widget guests only: opens sign-in after an order question. */
  onSignIn?: () => void
}

export function ChatView({
  conversationId,
  client,
  variant = "page",
  onNewChat,
  onSignIn,
}: ChatViewProps) {
  const chat = useChatThread(conversationId, client)
  const { thread, live, busy } = chat
  const composer = useRef<ComposerHandle>(null)
  const [announcement, setAnnouncement] = useState("")
  const endRef = useRef<HTMLDivElement>(null)
  const messages = thread.data?.messages ?? []
  const last = messages.at(-1)

  // Open at the newest message, then keep new text in view while it streams,
  // unless the reader has scrolled up.
  const scrolledToEnd = useRef(false)
  useEffect(() => {
    const end = endRef.current
    if (!end) return
    const fromBottom =
      document.documentElement.scrollHeight -
      window.scrollY -
      window.innerHeight
    if (!scrolledToEnd.current || fromBottom < 240) {
      end.scrollIntoView({ block: "end" })
    }
    scrolledToEnd.current = true
  }, [messages.length, live?.text, live?.pendingQuestion])

  // Announce finished replies once, rather than every streamed word. Agent replies
  // arrive by polling, so they're announced the same way.
  const announced = useRef<string | null>(null)
  useEffect(() => {
    if (busy || !last || last.sender === "customer") return
    if (announced.current === null) {
      announced.current = last.id // already on screen when the page opened
      return
    }
    if (announced.current === last.id) return
    announced.current = last.id
    setAnnouncement(
      `${last.sender === "agent" ? "Support team" : "Assistant"} replied: ${last.content}`
    )
  }, [busy, last])

  if (thread.isPending) return <LoadingState label="Loading conversation…" />
  if (thread.isError) {
    const missing =
      isApiError(thread.error, 404) || isApiError(thread.error, 422)
    if (variant === "widget") {
      return (
        <ErrorState
          title={
            missing
              ? "We couldn't find this chat"
              : "Couldn't load this conversation"
          }
          message={missing ? undefined : thread.error.message}
          onRetry={missing ? onNewChat : () => void thread.refetch()}
        />
      )
    }
    if (missing) {
      return (
        <>
          <h1 className="font-heading text-2xl font-medium tracking-tight">
            Conversation not found
          </h1>
          <EmptyState
            title="We couldn't find this conversation"
            description="It may belong to another account. Pick one from your list."
          >
            <Link
              href="/support"
              className={buttonVariants({ variant: "outline" })}
            >
              Back to support
            </Link>
          </EmptyState>
        </>
      )
    }
    return (
      <ErrorState
        title="Couldn't load this conversation"
        message={thread.error.message}
        onRetry={() => void thread.refetch()}
      />
    )
  }

  const conversation = thread.data
  const handoff = conversation.status === "handoff_requested"
  const withTeam = handoff || conversation.ticket_open
  const canRetry =
    !busy &&
    last !== undefined &&
    (last.sender === "customer" || last.status !== "complete")

  function actionsFor(message: ChatMessage) {
    const isLast = message.id === last?.id
    const saved = !message.id.startsWith("local-")
    const customer = !client.guest
    return {
      onRetry: isLast && canRetry ? () => void chat.retry() : undefined,
      onRate:
        customer && saved && message.status === "complete" && message.content
          ? (rating: Parameters<typeof chat.rate>[1]) =>
              chat.rate(message, rating)
          : undefined,
      // Still offered when the team was told automatically: asking raises the priority.
      onRequestPerson:
        customer &&
        !handoff &&
        (message.evidence === "weak" ||
          message.evidence === "needs_person" ||
          message.status === "failed")
          ? chat.requestPerson
          : undefined,
      onConfirm:
        customer && saved && message.proposal && !message.action
          ? () => chat.confirmRequest(message)
          : undefined,
      onSignIn:
        client.guest &&
        (message.evidence === "sign_in" ||
          message.evidence === "weak" ||
          message.evidence === "needs_person")
          ? onSignIn
          : undefined,
    }
  }

  return (
    <div className="flex flex-1 flex-col gap-4">
      {variant === "page" ? (
        <ThreadHeader title={conversation.title} handoff={handoff} />
      ) : null}

      {withTeam ? (
        <p
          role="status"
          data-testid="team-notice"
          className="flex items-start gap-2 rounded-xl bg-primary/5 p-3 text-sm ring-1 ring-primary/20"
        >
          <UserRound
            className="mt-0.5 size-4 shrink-0 text-primary"
            aria-hidden
          />
          {handoff
            ? "You asked for a person. Our support team has your request and will reply in this conversation."
            : "Our support team has been told about this conversation and will reply here."}
        </p>
      ) : null}

      <p role="status" aria-live="polite" className="sr-only">
        {announcement}
      </p>

      {messages.length === 0 && !live ? (
        <div className="flex flex-1 flex-col justify-center gap-4 py-8">
          <div className="flex flex-col gap-1 text-center">
            <p className="font-medium">How can we help?</p>
            <p className="text-sm text-muted-foreground">
              Ask in English, Hindi or Hinglish. Answers come from our store
              policies.
              {client.guest ? " Sign in to ask about your orders." : null}
            </p>
          </div>
          <ul
            className="flex flex-wrap justify-center gap-2"
            aria-label="Suggested questions"
          >
            {STARTERS.map((text) => (
              <li key={text}>
                <Button
                  variant="outline"
                  size="sm"
                  className="h-auto min-h-8 py-1.5 whitespace-normal"
                  onClick={() => composer.current?.fill(text)}
                >
                  {text}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <ol
          className="flex flex-1 flex-col gap-4"
          aria-label="Messages"
          aria-busy={busy}
        >
          {messages.map((message) =>
            message.sender === "customer" ? (
              <CustomerMessage key={message.id} content={message.content} />
            ) : message.sender === "agent" ? (
              <AgentMessage
                key={message.id}
                content={message.content}
                createdAt={message.created_at}
              />
            ) : live?.replacing && message.id === last?.id ? null : (
              <AssistantMessage
                key={message.id}
                message={message}
                actions={actionsFor(message)}
              />
            )
          )}
          {live?.pendingQuestion ? (
            <CustomerMessage content={live.pendingQuestion} sending />
          ) : null}
          {live ? (
            <AssistantMessage
              message={{
                id: "live",
                content: live.text,
                status: "complete",
                evidence: null,
                sources: live.sources,
                rating: null,
              }}
              streaming
              thinking={live.text === ""}
            />
          ) : null}
          {!busy && last?.sender === "customer" ? (
            <li className="flex items-center gap-2 text-sm text-muted-foreground">
              No reply yet.
              <Button
                variant="outline"
                size="sm"
                onClick={() => void chat.retry()}
              >
                Get a reply
              </Button>
            </li>
          ) : null}
        </ol>
      )}

      {chat.error ? (
        <div
          role="alert"
          className="flex items-start justify-between gap-2 rounded-xl bg-destructive/10 p-3 text-sm text-destructive"
        >
          <span>{chat.error}</span>
          <Button
            variant="ghost"
            size="icon"
            className="-my-1 size-7"
            aria-label="Dismiss"
            onClick={chat.dismissError}
          >
            <X aria-hidden />
          </Button>
        </div>
      ) : null}

      <Composer
        ref={composer}
        busy={busy}
        onSend={chat.send}
        onStop={chat.stop}
      />
      <div ref={endRef} />
    </div>
  )
}

function ThreadHeader({
  title,
  handoff,
}: {
  title: string | null
  handoff: boolean
}) {
  const router = useRouter()
  const start = useStartConversation()
  const create = useMutation({
    mutationFn: start,
    onSuccess: (conversation) => router.push(`/support/${conversation.id}`),
  })
  return (
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="flex min-w-0 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="font-heading text-2xl font-medium tracking-tight break-words">
            {title ?? "New conversation"}
          </h1>
          {handoff ? <Badge variant="secondary">Person requested</Badge> : null}
        </div>
        {create.isError ? (
          <p role="alert" className="text-sm text-destructive">
            Couldn&apos;t start a new chat. Please try again.
          </p>
        ) : null}
      </div>
      <Button
        variant="outline"
        disabled={create.isPending}
        onClick={() => create.mutate()}
      >
        <MessageSquarePlus aria-hidden />
        New chat
      </Button>
    </div>
  )
}
