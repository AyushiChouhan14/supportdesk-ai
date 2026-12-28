import { z } from "zod"

import { messageSchema } from "@/lib/schemas/chat"

/** Mirrors the server's limits (app/schemas/tickets.py). */
export const TICKETS_PAGE_SIZE = 20

export const TICKET_STATUSES = ["open", "resolved"] as const
export const TICKET_PRIORITIES = ["urgent", "high", "normal", "low"] as const
export const TICKET_CATEGORIES = [
  "refund",
  "return_exchange",
  "delivery",
  "payment",
  "order_status",
  "sizing",
  "other",
] as const
export const ASSIGNEE_FILTERS = ["any", "me", "unassigned"] as const

export const ticketStatusSchema = z.enum(TICKET_STATUSES)
export const ticketPrioritySchema = z.enum(TICKET_PRIORITIES)
export const ticketCategorySchema = z.enum(TICKET_CATEGORIES)
export type TicketStatus = z.infer<typeof ticketStatusSchema>
export type TicketPriority = z.infer<typeof ticketPrioritySchema>
export type TicketCategory = z.infer<typeof ticketCategorySchema>
export type AssigneeFilter = (typeof ASSIGNEE_FILTERS)[number]

export const PRIORITY_LABEL: Record<TicketPriority, string> = {
  urgent: "Urgent",
  high: "High",
  normal: "Normal",
  low: "Low",
}

export const CATEGORY_LABEL: Record<TicketCategory, string> = {
  refund: "Refund",
  return_exchange: "Return or exchange",
  delivery: "Delivery",
  payment: "Payment",
  order_status: "Order status",
  sizing: "Sizing",
  other: "Other",
}

export const REASON_LABEL = {
  customer_request: "Asked for a person",
  weak_evidence: "Assistant wasn't sure",
  tool_failure: "Order lookup failed",
} as const

export const staffSchema = z.object({
  id: z.string(),
  email: z.string(),
  role: z.enum(["agent", "admin"]),
})
export type Staff = z.infer<typeof staffSchema>

export const ticketSummarySchema = z.object({
  id: z.string(),
  conversation_id: z.string(),
  conversation_title: z.string().nullable(),
  customer_email: z.string(),
  status: ticketStatusSchema,
  priority: ticketPrioritySchema,
  category: ticketCategorySchema,
  reason: z.enum(["customer_request", "weak_evidence", "tool_failure"]),
  assignee: staffSchema.nullable(),
  preview: z.string().nullable(),
  suggestion_status: z.enum(["none", "pending", "ready", "failed"]),
  version: z.number().int().positive(),
  created_at: z.string(),
  updated_at: z.string(),
  replied_at: z.string().nullable(),
  resolved_at: z.string().nullable(),
})
export type TicketSummary = z.infer<typeof ticketSummarySchema>

export const ticketPageSchema = z.object({
  items: z.array(ticketSummarySchema),
  total: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
})
export type TicketPage = z.infer<typeof ticketPageSchema>
export const ticketMessageSchema = messageSchema.extend({
  author_email: z.string().nullable(),
})
export type TicketMessage = z.infer<typeof ticketMessageSchema>

export const ticketDetailSchema = ticketSummarySchema.extend({
  suggested_reply: z.string().nullable(),
  handoff_requested: z.boolean(),
  resolved_by: staffSchema.nullable(),
  messages: z.array(ticketMessageSchema),
})
export type TicketDetail = z.infer<typeof ticketDetailSchema>

export const staffListSchema = z.array(staffSchema)

export type InboxFilters = {
  status: TicketStatus
  priority: TicketPriority | null
  category: TicketCategory | null
  assignee: AssigneeFilter
  page: number
}

export const DEFAULT_FILTERS: InboxFilters = {
  status: "open",
  priority: null,
  category: null,
  assignee: "any",
  page: 1,
}

type RawParams = Record<string, string | string[] | undefined>

function first(value: string | string[] | undefined) {
  return Array.isArray(value) ? value[0] : value
}

function oneOf<T extends string>(
  options: readonly T[],
  value: string | undefined
): T | null {
  return options.find((option) => option === value) ?? null
}

/** Reads inbox filters from the URL. Unknown values fall back to the defaults. */
export function parseInboxFilters(params: RawParams): InboxFilters {
  const page = Number(first(params.page))
  return {
    status:
      oneOf(TICKET_STATUSES, first(params.status)) ?? DEFAULT_FILTERS.status,
    priority: oneOf(TICKET_PRIORITIES, first(params.priority)),
    category: oneOf(TICKET_CATEGORIES, first(params.category)),
    assignee:
      oneOf(ASSIGNEE_FILTERS, first(params.assignee)) ??
      DEFAULT_FILTERS.assignee,
    page: Number.isInteger(page) && page >= 1 && page <= 500 ? page : 1,
  }
}

/** The inbox URL for a set of filters, leaving defaults out. */
export function inboxHref(filters: InboxFilters): string {
  const params = new URLSearchParams()
  if (filters.status !== DEFAULT_FILTERS.status)
    params.set("status", filters.status)
  if (filters.priority) params.set("priority", filters.priority)
  if (filters.category) params.set("category", filters.category)
  if (filters.assignee !== DEFAULT_FILTERS.assignee)
    params.set("assignee", filters.assignee)
  if (filters.page > 1) params.set("page", String(filters.page))
  const query = params.toString()
  return query ? `/agent?${query}` : "/agent"
}

/** The API query for a set of filters. */
export function ticketsQuery(filters: InboxFilters): string {
  const params = new URLSearchParams({
    status: filters.status,
    assignee: filters.assignee,
    limit: String(TICKETS_PAGE_SIZE),
    offset: String((filters.page - 1) * TICKETS_PAGE_SIZE),
  })
  if (filters.priority) params.set("priority", filters.priority)
  if (filters.category) params.set("category", filters.category)
  return `/tickets?${params.toString()}`
}
