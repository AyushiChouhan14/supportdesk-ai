"use client"

import { useQuery, type UseQueryResult } from "@tanstack/react-query"
import { cn } from "cn"
import { Sparkles } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"

import { PriorityBadge, SelectField } from "@/components/agent/ticket-ui"
import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { buttonVariants } from "@/components/ui/button"
import { formatDateTime } from "@/lib/format"
import {
  ASSIGNEE_FILTERS,
  CATEGORY_LABEL,
  DEFAULT_FILTERS,
  PRIORITY_LABEL,
  REASON_LABEL,
  TICKET_CATEGORIES,
  TICKET_PRIORITIES,
  TICKETS_PAGE_SIZE,
  inboxHref,
  ticketPageSchema,
  ticketsQuery,
  type InboxFilters,
  type TicketPage,
  type TicketSummary,
} from "@/lib/schemas/tickets"

/** New tickets show up without a reload. */
export const INBOX_POLL_MS = 15_000

const ASSIGNEE_LABEL: Record<(typeof ASSIGNEE_FILTERS)[number], string> = {
  any: "Anyone",
  me: "Assigned to me",
  unassigned: "Unassigned",
}

const STATUS_OPTIONS = [
  { value: "open", label: "Open" },
  { value: "resolved", label: "Resolved" },
]
const PRIORITY_OPTIONS = [
  { value: "", label: "Any priority" },
  ...TICKET_PRIORITIES.map((p) => ({ value: p, label: PRIORITY_LABEL[p] })),
]
const CATEGORY_OPTIONS = [
  { value: "", label: "Any category" },
  ...TICKET_CATEGORIES.map((c) => ({ value: c, label: CATEGORY_LABEL[c] })),
]
const ASSIGNEE_OPTIONS = ASSIGNEE_FILTERS.map((a) => ({
  value: a,
  label: ASSIGNEE_LABEL[a],
}))

function isFiltered(filters: InboxFilters) {
  return (
    filters.status !== DEFAULT_FILTERS.status ||
    filters.priority !== null ||
    filters.category !== null ||
    filters.assignee !== DEFAULT_FILTERS.assignee
  )
}

export function TicketInbox({ filters }: { filters: InboxFilters }) {
  const user = useCurrentUser()
  const { request } = useAuth()
  const router = useRouter()

  const tickets = useQuery({
    queryKey: ["tenant", user.tenant.id, "tickets", "list", filters],
    queryFn: () => request(ticketsQuery(filters), ticketPageSchema),
    retry: false,
    refetchInterval: INBOX_POLL_MS,
  })

  const change = (patch: Partial<InboxFilters>) =>
    router.push(inboxHref({ ...filters, ...patch, page: 1 }))

  return (
    <div className="flex flex-col gap-4">
      <search
        aria-label="Filter tickets"
        className="grid grid-cols-2 gap-2 sm:grid-cols-4"
      >
        <SelectField
          label="Status"
          value={filters.status}
          options={STATUS_OPTIONS}
          onChange={(value) =>
            change({ status: value === "resolved" ? "resolved" : "open" })
          }
        />
        <SelectField
          label="Priority"
          value={filters.priority ?? ""}
          options={PRIORITY_OPTIONS}
          onChange={(value) =>
            change({
              priority: TICKET_PRIORITIES.find((p) => p === value) ?? null,
            })
          }
        />
        <SelectField
          label="Category"
          value={filters.category ?? ""}
          options={CATEGORY_OPTIONS}
          onChange={(value) =>
            change({
              category: TICKET_CATEGORIES.find((c) => c === value) ?? null,
            })
          }
        />
        <SelectField
          label="Assigned"
          value={filters.assignee}
          options={ASSIGNEE_OPTIONS}
          onChange={(value) =>
            change({
              assignee: ASSIGNEE_FILTERS.find((a) => a === value) ?? "any",
            })
          }
        />
      </search>

      <InboxResults filters={filters} query={tickets} currentUserId={user.id} />
    </div>
  )
}

function InboxResults({
  filters,
  query,
  currentUserId,
}: {
  filters: InboxFilters
  query: UseQueryResult<TicketPage>
  currentUserId: string
}) {
  if (query.isPending) return <LoadingState label="Loading tickets…" />
  if (query.isError) {
    return (
      <ErrorState
        title="Couldn't load tickets"
        message={query.error.message}
        onRetry={() => void query.refetch()}
      />
    )
  }

  const { items, total } = query.data
  const offset = (filters.page - 1) * TICKETS_PAGE_SIZE
  const pageCount = Math.max(1, Math.ceil(total / TICKETS_PAGE_SIZE))
  const outline = buttonVariants({ variant: "outline" })

  if (items.length === 0) {
    if (total > 0) {
      return (
        <EmptyState
          title="Nothing on this page"
          description={`These filters have ${pageCount} page${pageCount === 1 ? "" : "s"}.`}
        >
          <Link href={inboxHref({ ...filters, page: 1 })} className={outline}>
            Go to the first page
          </Link>
        </EmptyState>
      )
    }
    return isFiltered(filters) ? (
      <EmptyState
        title="No tickets match these filters"
        description="Try a different status, priority, category or assignee."
      >
        <Link href={inboxHref(DEFAULT_FILTERS)} className={outline}>
          Clear filters
        </Link>
      </EmptyState>
    ) : (
      <EmptyState
        title="No open tickets"
        description="When a customer asks for a person, or the assistant can't answer, the conversation appears here."
      />
    )
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground" aria-live="polite">
        Showing {offset + 1}–{offset + items.length} of {total} {filters.status}{" "}
        ticket{total === 1 ? "" : "s"}
      </p>
      <ul className="flex flex-col gap-2" aria-label="Tickets">
        {items.map((ticket) => (
          <li key={ticket.id}>
            <TicketRow ticket={ticket} currentUserId={currentUserId} />
          </li>
        ))}
      </ul>
      {pageCount > 1 ? (
        <Pagination filters={filters} pageCount={pageCount} />
      ) : null}
    </div>
  )
}

function TicketRow({
  ticket,
  currentUserId,
}: {
  ticket: TicketSummary
  currentUserId: string
}) {
  const assignee = ticket.assignee
    ? ticket.assignee.id === currentUserId
      ? "You"
      : ticket.assignee.email
    : "Unassigned"
  return (
    <Link
      href={`/agent/tickets/${ticket.id}`}
      data-testid="ticket-row"
      className="flex flex-col gap-2 rounded-xl p-4 ring-1 ring-foreground/10 outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50"
    >
      <span className="flex flex-wrap items-center gap-2">
        <PriorityBadge priority={ticket.priority} />
        <span className="text-sm font-medium">
          {CATEGORY_LABEL[ticket.category]}
        </span>
        <span className="text-xs text-muted-foreground">
          · {REASON_LABEL[ticket.reason]}
        </span>
        {ticket.status === "open" && ticket.suggestion_status === "ready" ? (
          <span className="flex items-center gap-1 text-xs text-primary">
            <Sparkles className="size-3.5" aria-hidden />
            Suggestion ready
          </span>
        ) : null}
      </span>
      <span className="font-medium break-words">
        {ticket.conversation_title ?? "Untitled conversation"}
      </span>
      {ticket.preview ? (
        <span className="line-clamp-2 text-sm break-words text-muted-foreground">
          {ticket.preview}
        </span>
      ) : null}
      <span className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <span className="break-all">{ticket.customer_email}</span>
        <span className={cn(!ticket.assignee && "text-foreground")}>
          {assignee}
        </span>
        <span>
          {ticket.resolved_at
            ? `Resolved ${formatDateTime(ticket.resolved_at)}`
            : `Opened ${formatDateTime(ticket.created_at)}`}
        </span>
        {ticket.status === "open" && ticket.replied_at ? (
          <span>Replied</span>
        ) : null}
      </span>
    </Link>
  )
}

function Pagination({
  filters,
  pageCount,
}: {
  filters: InboxFilters
  pageCount: number
}) {
  const link = buttonVariants({ variant: "outline" })
  const disabled = cn(link, "pointer-events-none opacity-50")
  const { page } = filters
  return (
    <nav
      aria-label="Ticket pages"
      className="flex items-center justify-between gap-2"
    >
      {page > 1 ? (
        <Link href={inboxHref({ ...filters, page: page - 1 })} className={link}>
          Previous
        </Link>
      ) : (
        <span aria-disabled="true" className={disabled}>
          Previous
        </span>
      )}
      <span className="text-sm text-muted-foreground">
        Page {page} of {pageCount}
      </span>
      {page < pageCount ? (
        <Link href={inboxHref({ ...filters, page: page + 1 })} className={link}>
          Next
        </Link>
      ) : (
        <span aria-disabled="true" className={disabled}>
          Next
        </span>
      )}
    </nav>
  )
}
