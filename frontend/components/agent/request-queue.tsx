"use client"

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query"
import { cn } from "cn"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { useId, useRef, useState } from "react"

import { SelectField } from "@/components/agent/ticket-ui"
import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { Badge } from "@/components/ui/badge"
import { Button, buttonVariants } from "@/components/ui/button"
import { formatDateTime, formatDay, formatPaise } from "@/lib/format"
import {
  ACTION_STATUSES,
  ACTION_TYPES,
  DEFAULT_REQUEST_FILTERS,
  MAX_DECISION_NOTE_CHARS,
  REQUESTS_PAGE_SIZE,
  STATUS_LABEL,
  TYPE_LABEL,
  actionSummarySchema,
  actionPageSchema,
  requestsHref,
  requestsQuery,
  type ActionPage,
  type ActionSummary,
  type RequestFilters,
} from "@/lib/schemas/actions"

/** New requests show up without a reload. */
export const QUEUE_POLL_MS = 15_000

const STATUS_OPTIONS = [
  { value: "pending", label: "Pending" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
]
const TYPE_OPTIONS = [
  { value: "", label: "Returns and exchanges" },
  ...ACTION_TYPES.map((t) => ({ value: t, label: `${TYPE_LABEL[t]}s` })),
]

export function RequestQueue({ filters }: { filters: RequestFilters }) {
  const user = useCurrentUser()
  const { request } = useAuth()
  const router = useRouter()

  const requests = useQuery({
    queryKey: ["tenant", user.tenant.id, "actions", "list", filters],
    queryFn: () => request(requestsQuery(filters), actionPageSchema),
    retry: false,
    refetchInterval: QUEUE_POLL_MS,
  })

  const change = (patch: Partial<RequestFilters>) =>
    router.push(requestsHref({ ...filters, ...patch, page: 1 }))

  return (
    <div className="flex flex-col gap-4">
      <search
        aria-label="Filter requests"
        className="grid grid-cols-2 gap-2 sm:max-w-md"
      >
        <SelectField
          label="Status"
          value={filters.status}
          options={STATUS_OPTIONS}
          onChange={(value) =>
            change({
              status:
                ACTION_STATUSES.find((s) => s === value) ??
                DEFAULT_REQUEST_FILTERS.status,
            })
          }
        />
        <SelectField
          label="Type"
          value={filters.type ?? ""}
          options={TYPE_OPTIONS}
          onChange={(value) =>
            change({ type: ACTION_TYPES.find((t) => t === value) ?? null })
          }
        />
      </search>
      <QueueResults filters={filters} query={requests} />
    </div>
  )
}

function QueueResults({
  filters,
  query,
}: {
  filters: RequestFilters
  query: UseQueryResult<ActionPage>
}) {
  if (query.isPending) return <LoadingState label="Loading requests…" />
  if (query.isError) {
    return (
      <ErrorState
        title="Couldn't load requests"
        message={query.error.message}
        onRetry={() => void query.refetch()}
      />
    )
  }

  const { items, total } = query.data
  const offset = (filters.page - 1) * REQUESTS_PAGE_SIZE
  const pageCount = Math.max(1, Math.ceil(total / REQUESTS_PAGE_SIZE))
  const outline = buttonVariants({ variant: "outline" })
  const filtered =
    filters.status !== DEFAULT_REQUEST_FILTERS.status || filters.type !== null

  if (items.length === 0) {
    if (total > 0) {
      return (
        <EmptyState
          title="Nothing on this page"
          description={`These filters have ${pageCount} page${pageCount === 1 ? "" : "s"}.`}
        >
          <Link
            href={requestsHref({ ...filters, page: 1 })}
            className={outline}
          >
            Go to the first page
          </Link>
        </EmptyState>
      )
    }
    return filtered ? (
      <EmptyState
        title="No requests match these filters"
        description="Try a different status or type."
      >
        <Link href={requestsHref(DEFAULT_REQUEST_FILTERS)} className={outline}>
          Show pending requests
        </Link>
      </EmptyState>
    ) : (
      <EmptyState
        title="No pending requests"
        description="When a customer confirms a return or exchange in chat, it appears here for review."
      />
    )
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground" aria-live="polite">
        Showing {offset + 1}–{offset + items.length} of {total} {filters.status}{" "}
        request{total === 1 ? "" : "s"}
      </p>
      <ul className="flex flex-col gap-2" aria-label="Requests">
        {items.map((item) => (
          <li key={item.id}>
            <RequestRow item={item} />
          </li>
        ))}
      </ul>
      {pageCount > 1 ? (
        <Pagination filters={filters} pageCount={pageCount} />
      ) : null}
    </div>
  )
}

type Decision = { verb: "approve" } | { verb: "reject"; note: string }

function RequestRow({ item }: { item: ActionSummary }) {
  const user = useCurrentUser()
  const { request } = useAuth()
  const queryClient = useQueryClient()
  const [rejecting, setRejecting] = useState(false)
  const [note, setNote] = useState("")
  const noteId = useId()
  const listKey = ["tenant", user.tenant.id, "actions", "list"]
  // Set synchronously, so a double click can't send twice before the re-render.
  const inFlight = useRef(false)

  const decide = useMutation({
    mutationFn: (decision: Decision) =>
      request(
        `/actions/${encodeURIComponent(item.id)}/${decision.verb}`,
        actionSummarySchema,
        {
          method: "POST",
          body:
            decision.verb === "reject"
              ? JSON.stringify({ note: decision.note.trim() || null })
              : undefined,
        }
      ),
    onSuccess: () => setRejecting(false),
    // Decided or changed by someone else meanwhile: show the current state either way.
    onSettled: () => {
      inFlight.current = false
      void queryClient.invalidateQueries({ queryKey: listKey })
    },
  })

  function send(decision: Decision) {
    if (inFlight.current) return
    inFlight.current = true
    decide.mutate(decision)
  }

  const pending = item.status === "pending"
  const busy = decide.isPending

  return (
    <article
      data-testid="request-row"
      aria-labelledby={`${item.id}-title`}
      className="flex flex-col gap-3 rounded-xl p-4 ring-1 ring-foreground/10"
    >
      <header className="flex flex-wrap items-center gap-2">
        <Badge variant="outline">{TYPE_LABEL[item.type]}</Badge>
        <h2 id={`${item.id}-title`} className="font-medium break-words">
          {item.product_name} ({item.size}, {item.colour})
          {item.quantity > 1 ? ` × ${item.quantity}` : ""}
        </h2>
        <span
          className={cn(
            "text-xs",
            item.status === "approved" && "text-primary",
            item.status === "rejected" && "text-destructive",
            item.status === "pending" && "text-muted-foreground"
          )}
        >
          {STATUS_LABEL[item.status]}
        </span>
      </header>

      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_1fr_auto_1fr]">
        <dt className="text-muted-foreground">Customer</dt>
        <dd className="break-all">{item.customer_email}</dd>
        <dt className="text-muted-foreground">Order</dt>
        <dd>{item.order_number}</dd>
        <dt className="text-muted-foreground">Requested</dt>
        <dd>{formatDateTime(item.requested_at)}</dd>
        <dt className="text-muted-foreground">Window</dt>
        <dd
          className={cn(
            !item.within_window_when_requested && "text-destructive"
          )}
        >
          {item.within_window_when_requested
            ? `Asked in time${item.last_return_date ? ` (by ${formatDay(item.last_return_date)})` : ""}`
            : "Asked after the window closed"}
        </dd>
        {item.type === "exchange" ? (
          <>
            <dt className="text-muted-foreground">New size</dt>
            <dd>
              {item.size} → {item.new_size}{" "}
              <span
                className={cn(
                  "text-muted-foreground",
                  (item.new_size_stock ?? 0) < item.quantity &&
                    "text-destructive"
                )}
              >
                ({item.new_size_stock ?? 0} in stock)
              </span>
            </dd>
          </>
        ) : (
          <>
            <dt className="text-muted-foreground">Refund</dt>
            <dd>
              {formatPaise(item.refund_paise ?? 0)}{" "}
              <span className="text-muted-foreground">(simulated)</span>
            </dd>
          </>
        )}
        {item.decided_by ? (
          <>
            <dt className="text-muted-foreground">Decided</dt>
            <dd className="break-all">
              {item.decided_by.email}
              {item.decided_at ? `, ${formatDateTime(item.decided_at)}` : ""}
            </dd>
          </>
        ) : null}
        {item.decision_note ? (
          <>
            <dt className="text-muted-foreground">Reason</dt>
            <dd className="break-words">{item.decision_note}</dd>
          </>
        ) : null}
      </dl>

      {pending ? (
        rejecting ? (
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault()
              send({ verb: "reject", note })
            }}
          >
            <label htmlFor={noteId} className="text-sm font-medium">
              Reason for the customer (optional)
            </label>
            <textarea
              id={noteId}
              value={note}
              maxLength={MAX_DECISION_NOTE_CHARS}
              onChange={(event) => setNote(event.target.value)}
              rows={2}
              className="w-full rounded-lg border border-input bg-background px-3 py-2 text-base outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 md:text-sm dark:bg-input/30"
            />
            <div className="flex flex-wrap gap-2">
              <Button type="submit" variant="destructive" disabled={busy}>
                {busy ? "Rejecting…" : "Reject request"}
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={() => setRejecting(false)}
              >
                Cancel
              </Button>
            </div>
          </form>
        ) : (
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy} onClick={() => send({ verb: "approve" })}>
              {busy ? "Approving…" : "Approve"}
            </Button>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => {
                decide.reset()
                setRejecting(true)
              }}
            >
              Reject…
            </Button>
          </div>
        )
      ) : null}

      {decide.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {decide.error.message}
        </p>
      ) : null}
    </article>
  )
}

function Pagination({
  filters,
  pageCount,
}: {
  filters: RequestFilters
  pageCount: number
}) {
  const link = buttonVariants({ variant: "outline" })
  const disabled = cn(link, "pointer-events-none opacity-50")
  const { page } = filters
  return (
    <nav
      aria-label="Request pages"
      className="flex items-center justify-between gap-2"
    >
      {page > 1 ? (
        <Link
          href={requestsHref({ ...filters, page: page - 1 })}
          className={link}
        >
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
        <Link
          href={requestsHref({ ...filters, page: page + 1 })}
          className={link}
        >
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
