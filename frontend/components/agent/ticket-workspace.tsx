"use client"

import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from "@tanstack/react-query"
import { cn } from "cn"
import {
  CheckCircle2,
  Loader2,
  SendHorizontal,
  Sparkles,
  UserRound,
} from "lucide-react"
import Link from "next/link"
import { useEffect, useId, useRef, useState } from "react"

import { PriorityBadge, SelectField } from "@/components/agent/ticket-ui"
import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { Badge } from "@/components/ui/badge"
import { Button, buttonVariants } from "@/components/ui/button"
import { ApiError } from "@/lib/api"
import { isApiError } from "@/lib/auth-api"
import { formatDateTime } from "@/lib/format"
import { cleanMessage, MAX_MESSAGE_CHARS } from "@/lib/schemas/chat"
import {
  CATEGORY_LABEL,
  PRIORITY_LABEL,
  REASON_LABEL,
  TICKET_CATEGORIES,
  TICKET_PRIORITIES,
  staffListSchema,
  ticketDetailSchema,
  type TicketCategory,
  type TicketDetail,
  type TicketMessage,
  type TicketPriority,
} from "@/lib/schemas/tickets"

/** How often an open ticket is refreshed, so agents see each other's changes. */
export const TICKET_POLL_MS = 5000

type Change =
  | {
      kind: "update"
      body: {
        assigned_to?: string | null
        priority?: TicketPriority
        category?: TicketCategory
        status?: "resolved"
      }
    }
  | { kind: "reply"; content: string }
  | { kind: "suggest" }

const SUCCESS: Record<Change["kind"], string> = {
  update: "Ticket updated.",
  reply: "Reply sent to the customer.",
  suggest: "Drafting a new suggestion.",
}

function errorText(error: unknown) {
  return error instanceof ApiError
    ? error.message
    : "Something went wrong. Please try again."
}

export function TicketWorkspace({ ticketId }: { ticketId: string }) {
  const user = useCurrentUser()
  const { request } = useAuth()
  const queryClient = useQueryClient()
  const key: QueryKey = [
    "tenant",
    user.tenant.id,
    "tickets",
    "detail",
    ticketId,
  ]
  const path = `/tickets/${encodeURIComponent(ticketId)}`

  const [announcement, setAnnouncement] = useState("")
  const [actionError, setActionError] = useState<string | null>(null)
  // Versions this agent's own writes produced; any other new version came from elsewhere.
  const ownVersions = useRef(new Set<number>())
  const lastVersion = useRef<number | null>(null)

  const save = useMutation({
    mutationFn: async ({
      change,
      version,
    }: {
      change: Change
      version: number
    }) => {
      // A poll that started before this write must not replace its result.
      await queryClient.cancelQueries({ queryKey: key, exact: true })
      if (change.kind === "suggest") {
        return request(`${path}/suggestion`, ticketDetailSchema, {
          method: "POST",
        })
      }
      const body =
        change.kind === "reply"
          ? { version, content: change.content }
          : { version, ...change.body }
      return request(
        change.kind === "reply" ? `${path}/reply` : path,
        ticketDetailSchema,
        {
          method: change.kind === "reply" ? "POST" : "PATCH",
          body: JSON.stringify(body),
        }
      )
    },
    onMutate: () => setActionError(null),
    onSuccess: (updated, { change }) => {
      ownVersions.current.add(updated.version)
      queryClient.setQueryData(key, updated)
      setAnnouncement(SUCCESS[change.kind])
    },
    onError: (error) => {
      setActionError(errorText(error))
      // Someone else changed the ticket: show what they did.
      if (isApiError(error, 409)) {
        void queryClient.invalidateQueries({ queryKey: key, exact: true })
      }
    },
    onSettled: () =>
      void queryClient.invalidateQueries({
        queryKey: ["tenant", user.tenant.id, "tickets", "list"],
      }),
  })

  const ticket = useQuery({
    queryKey: key,
    queryFn: () => request(path, ticketDetailSchema),
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.status === "open" && !save.isPending
        ? TICKET_POLL_MS
        : false,
  })

  const assignees = useQuery({
    queryKey: ["tenant", user.tenant.id, "tickets", "assignees"],
    queryFn: () => request("/tickets/assignees", staffListSchema),
    retry: false,
    staleTime: 60_000,
  })

  // Tell the agent when a poll brings in someone else's change.
  const version = ticket.data?.version
  useEffect(() => {
    if (version === undefined) return
    const before = lastVersion.current
    lastVersion.current = version
    if (
      before !== null &&
      version > before &&
      !ownVersions.current.has(version)
    ) {
      setAnnouncement(
        "This ticket was just updated. You're seeing the latest version."
      )
    }
  }, [version])

  if (ticket.isPending) return <LoadingState label="Loading ticket…" />
  if (ticket.isError) {
    if (isApiError(ticket.error, 404) || isApiError(ticket.error, 422)) {
      return (
        <EmptyState
          title="Ticket not found"
          description="It may have been removed, or it belongs to another store."
        >
          <Link
            href="/agent"
            className={buttonVariants({ variant: "outline" })}
          >
            Back to the queue
          </Link>
        </EmptyState>
      )
    }
    return (
      <ErrorState
        title="Couldn't load this ticket"
        message={ticket.error.message}
        onRetry={() => void ticket.refetch()}
      />
    )
  }

  const data = ticket.data
  const open = data.status === "open"
  const mine = data.assignee?.id === user.id
  const assignedElsewhere = data.assignee !== null && !mine
  const busy = save.isPending
  const apply = (change: Change) =>
    save.mutate({ change, version: data.version })

  return (
    <div className="flex flex-col gap-6">
      <p role="status" aria-live="polite" className="sr-only">
        {announcement}
      </p>
      <TicketHeader ticket={data} />

      {actionError ? (
        <p
          role="alert"
          className="rounded-xl bg-destructive/10 p-3 text-sm text-destructive"
        >
          {actionError}
        </p>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
        <div className="flex min-w-0 flex-col gap-6">
          <Transcript messages={data.messages} />
          {open ? (
            <ReplyBox
              key={data.id}
              ticket={data}
              busy={busy}
              blockedBy={assignedElsewhere ? data.assignee?.email : undefined}
              onSend={(content) =>
                new Promise<boolean>((resolve) =>
                  save.mutate(
                    {
                      change: { kind: "reply", content },
                      version: data.version,
                    },
                    {
                      onSuccess: () => resolve(true),
                      onError: () => resolve(false),
                    }
                  )
                )
              }
              onSuggest={() => apply({ kind: "suggest" })}
            />
          ) : (
            <p className="flex items-center gap-2 rounded-xl bg-muted p-3 text-sm">
              <CheckCircle2 className="size-4 text-primary" aria-hidden />
              Resolved
              {data.resolved_by ? ` by ${data.resolved_by.email}` : ""}
              {data.resolved_at
                ? ` on ${formatDateTime(data.resolved_at)}`
                : ""}
              . If the customer needs more help, they&apos;ll get a new ticket.
            </p>
          )}
        </div>

        <aside
          aria-label="Ticket details"
          className="flex flex-col gap-4 rounded-xl p-4 ring-1 ring-foreground/10 lg:self-start"
        >
          <SelectField
            label="Assigned to"
            value={data.assignee?.id ?? ""}
            disabled={!open || busy || assignees.isPending}
            options={[
              { value: "", label: "Unassigned" },
              ...(assignees.data ?? (data.assignee ? [data.assignee] : [])).map(
                (staff) => ({
                  value: staff.id,
                  label:
                    staff.id === user.id ? `${staff.email} (you)` : staff.email,
                })
              ),
            ]}
            onChange={(value) =>
              apply({ kind: "update", body: { assigned_to: value || null } })
            }
          />
          {assignees.isError ? (
            <p className="text-xs text-destructive">
              Couldn&apos;t load the team list.
            </p>
          ) : null}
          {open && !mine ? (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() =>
                apply({ kind: "update", body: { assigned_to: user.id } })
              }
            >
              <UserRound aria-hidden />
              Assign to me
            </Button>
          ) : null}
          <SelectField
            label="Priority"
            value={data.priority}
            disabled={!open || busy}
            options={TICKET_PRIORITIES.map((p) => ({
              value: p,
              label: PRIORITY_LABEL[p],
            }))}
            onChange={(value) => {
              const priority = TICKET_PRIORITIES.find((p) => p === value)
              if (priority) apply({ kind: "update", body: { priority } })
            }}
          />
          <SelectField
            label="Category"
            value={data.category}
            disabled={!open || busy}
            options={TICKET_CATEGORIES.map((c) => ({
              value: c,
              label: CATEGORY_LABEL[c],
            }))}
            onChange={(value) => {
              const category = TICKET_CATEGORIES.find((c) => c === value)
              if (category) apply({ kind: "update", body: { category } })
            }}
          />
          {open ? (
            <ResolveButton
              busy={busy}
              onResolve={() =>
                apply({ kind: "update", body: { status: "resolved" } })
              }
            />
          ) : null}
          <p className="text-xs text-muted-foreground">
            Version {data.version}
          </p>
        </aside>
      </div>
    </div>
  )
}

function TicketHeader({ ticket }: { ticket: TicketDetail }) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="font-heading text-2xl font-medium tracking-tight break-words">
          {ticket.conversation_title ?? "Untitled conversation"}
        </h1>
        <PriorityBadge priority={ticket.priority} />
        <Badge variant={ticket.status === "open" ? "secondary" : "outline"}>
          {ticket.status === "open" ? "Open" : "Resolved"}
        </Badge>
      </div>
      <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
        <span className="break-all">{ticket.customer_email}</span>
        <span>{CATEGORY_LABEL[ticket.category]}</span>
        <span>{REASON_LABEL[ticket.reason]}</span>
        <span>Opened {formatDateTime(ticket.created_at)}</span>
      </p>
    </div>
  )
}

const SENDER_LABEL: Record<TicketMessage["sender"], string> = {
  customer: "Customer",
  assistant: "Assistant",
  agent: "Agent",
}

function Transcript({ messages }: { messages: TicketMessage[] }) {
  if (messages.length === 0) {
    return (
      <EmptyState
        title="No messages yet"
        description="The customer hasn't written anything in this conversation."
      />
    )
  }
  return (
    <section aria-labelledby="transcript-title" className="flex flex-col gap-3">
      <h2 id="transcript-title" className="font-medium">
        Conversation
      </h2>
      <ol className="flex flex-col gap-3" aria-label="Conversation messages">
        {messages.map((message) => (
          <li
            key={message.id}
            data-testid={`transcript-${message.sender}`}
            className={cn(
              "flex flex-col gap-1",
              message.sender === "customer" ? "items-start" : "items-end"
            )}
          >
            <span className="text-xs text-muted-foreground">
              <span className="font-medium text-foreground">
                {message.sender === "agent"
                  ? (message.author_email ?? "Former agent")
                  : SENDER_LABEL[message.sender]}
              </span>{" "}
              · {formatDateTime(message.created_at)}
              {message.status !== "complete" ? ` · ${message.status}` : ""}
            </span>
            <p
              className={cn(
                "max-w-[90%] rounded-2xl px-4 py-2 break-words whitespace-pre-wrap",
                message.sender === "customer" && "rounded-bl-md bg-muted",
                message.sender === "assistant" &&
                  "rounded-br-md ring-1 ring-foreground/10",
                message.sender === "agent" &&
                  "rounded-br-md bg-primary/10 ring-1 ring-primary/20"
              )}
            >
              {message.content || (
                <span className="text-muted-foreground">(no text)</span>
              )}
            </p>
          </li>
        ))}
      </ol>
    </section>
  )
}

function ReplyBox({
  ticket,
  busy,
  blockedBy,
  onSend,
  onSuggest,
}: {
  ticket: TicketDetail
  busy: boolean
  blockedBy: string | undefined
  onSend: (content: string) => Promise<boolean>
  onSuggest: () => void
}) {
  const inputId = useId()
  const hintId = useId()
  const suggestion =
    ticket.suggestion_status === "ready" ? ticket.suggested_reply : null
  // Until the agent types, the box shows the latest suggestion (only before the first
  // reply). It is only ever sent from here, by pressing Send.
  const [edited, setDraft] = useState<string | null>(null)
  const draft =
    edited ?? (suggestion && ticket.replied_at === null ? suggestion : "")

  const trimmed = cleanMessage(draft)
  const tooLong = draft.length > MAX_MESSAGE_CHARS
  const canSend = !busy && !blockedBy && trimmed !== "" && !tooLong

  async function send() {
    if (!canSend) return
    if (await onSend(trimmed)) setDraft("")
  }

  return (
    <section
      aria-labelledby={`${inputId}-title`}
      className="flex flex-col gap-2"
    >
      <h2 id={`${inputId}-title`} className="font-medium">
        Reply to the customer
      </h2>
      <SuggestionStatus
        ticket={ticket}
        busy={busy}
        draft={draft}
        onUse={setDraft}
        onSuggest={onSuggest}
      />
      <label htmlFor={inputId} className="sr-only">
        Reply to the customer
      </label>
      <textarea
        id={inputId}
        rows={6}
        value={draft}
        aria-describedby={hintId}
        aria-invalid={tooLong || undefined}
        placeholder="Write a reply…"
        onChange={(event) => setDraft(event.target.value)}
        className="min-h-32 w-full resize-y rounded-lg border border-input bg-transparent px-3 py-2 text-base outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 aria-invalid:border-destructive md:text-sm dark:bg-input/30"
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p id={hintId} className="text-xs text-muted-foreground">
          {blockedBy
            ? `Assigned to ${blockedBy}. Assign it to yourself to reply.`
            : "Nothing is sent until you press Send. Replying assigns the ticket to you."}
          {draft.length > MAX_MESSAGE_CHARS - 200 ? (
            <span className={cn("ml-2", tooLong && "text-destructive")}>
              {draft.length}/{MAX_MESSAGE_CHARS}
            </span>
          ) : null}
        </p>
        <Button disabled={!canSend} onClick={() => void send()}>
          {busy ? (
            <Loader2
              className="animate-spin motion-reduce:animate-none"
              aria-hidden
            />
          ) : (
            <SendHorizontal aria-hidden />
          )}
          Send reply
        </Button>
      </div>
    </section>
  )
}

function SuggestionStatus({
  ticket,
  busy,
  draft,
  onUse,
  onSuggest,
}: {
  ticket: TicketDetail
  busy: boolean
  draft: string
  onUse: (text: string) => void
  onSuggest: () => void
}) {
  const box =
    "flex flex-wrap items-center gap-2 rounded-xl bg-primary/5 p-3 text-sm ring-1 ring-primary/20"
  switch (ticket.suggestion_status) {
    case "pending":
      return (
        <p role="status" className={box}>
          <Loader2
            className="size-4 animate-spin text-primary motion-reduce:animate-none"
            aria-hidden
          />
          Drafting a suggested reply…
        </p>
      )
    case "ready":
      return (
        <div className={box} data-testid="suggestion">
          <Sparkles className="size-4 text-primary" aria-hidden />
          <span className="flex-1">
            AI-suggested reply. Check it against the conversation and edit it
            before sending.
          </span>
          {ticket.suggested_reply && draft !== ticket.suggested_reply ? (
            <Button
              variant="outline"
              size="sm"
              onClick={() => onUse(ticket.suggested_reply ?? "")}
            >
              Use suggestion
            </Button>
          ) : null}
          <Button variant="ghost" size="sm" disabled={busy} onClick={onSuggest}>
            Draft again
          </Button>
        </div>
      )
    case "failed":
      return (
        <div className={box}>
          <span className="flex-1">
            Couldn&apos;t draft a suggestion. You can write the reply yourself.
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={onSuggest}
          >
            Try again
          </Button>
        </div>
      )
    case "none":
      return (
        <div className={box}>
          <span className="flex-1">No suggested reply yet.</span>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={onSuggest}
          >
            <Sparkles aria-hidden />
            Draft a suggestion
          </Button>
        </div>
      )
  }
}

function ResolveButton({
  busy,
  onResolve,
}: {
  busy: boolean
  onResolve: () => void
}) {
  const [confirming, setConfirming] = useState(false)
  const resolveRef = useRef<HTMLButtonElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    if (confirming) cancelRef.current?.focus()
  }, [confirming])

  if (!confirming) {
    return (
      <Button
        ref={resolveRef}
        disabled={busy}
        onClick={() => setConfirming(true)}
      >
        <CheckCircle2 aria-hidden />
        Resolve
      </Button>
    )
  }
  return (
    <div className="flex flex-col gap-2 rounded-lg bg-muted p-3 text-sm">
      <span>Resolve this ticket? Any unsent reply is discarded.</span>
      <div className="flex gap-2">
        <Button
          ref={cancelRef}
          variant="outline"
          size="sm"
          onClick={() => {
            setConfirming(false)
            requestAnimationFrame(() => resolveRef.current?.focus())
          }}
        >
          Cancel
        </Button>
        <Button
          size="sm"
          disabled={busy}
          onClick={() => {
            setConfirming(false)
            onResolve()
          }}
        >
          Resolve ticket
        </Button>
      </div>
    </div>
  )
}
