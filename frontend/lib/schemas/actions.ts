import { z } from "zod"

/** Mirrors the server's limits (app/schemas/actions.py, app/core/actions.py). */
export const REQUESTS_PAGE_SIZE = 20
export const MAX_DECISION_NOTE_CHARS = 500

export const ACTION_TYPES = ["return", "exchange"] as const
export const ACTION_STATUSES = ["pending", "approved", "rejected"] as const

export const actionTypeSchema = z.enum(ACTION_TYPES)
export const actionStatusSchema = z.enum(ACTION_STATUSES)
export type ActionType = z.infer<typeof actionTypeSchema>
export type ActionStatus = z.infer<typeof actionStatusSchema>

export const TYPE_LABEL: Record<ActionType, string> = {
  return: "Return",
  exchange: "Exchange",
}

export const STATUS_LABEL: Record<ActionStatus, string> = {
  pending: "Waiting for review",
  approved: "Approved",
  rejected: "Not approved",
}

/** A return or exchange the assistant offers; nothing is requested until Confirm. */
export const proposalSchema = z.object({
  type: actionTypeSchema,
  order_number: z.string(),
  item_number: z.number().int().positive(),
  product_name: z.string(),
  size: z.string(),
  colour: z.string(),
  quantity: z.number().int().positive(),
  new_size: z.string().nullable(),
  refund_paise: z.number().int().nonnegative().nullable(),
  last_return_date: z.string(),
})
export type Proposal = z.infer<typeof proposalSchema>

/** The request confirmed from a proposal, shown under it. */
export const messageActionSchema = z.object({
  id: z.string(),
  type: actionTypeSchema,
  status: actionStatusSchema,
  decision_note: z.string().nullable(),
  requested_at: z.string(),
  decided_at: z.string().nullable(),
})
export type MessageAction = z.infer<typeof messageActionSchema>

export const actionSchema = z.object({
  id: z.string(),
  type: actionTypeSchema,
  status: actionStatusSchema,
  message_id: z.string().nullable(),
  conversation_id: z.string().nullable(),
  order_number: z.string(),
  product_name: z.string(),
  size: z.string(),
  colour: z.string(),
  quantity: z.number().int().positive(),
  new_size: z.string().nullable(),
  refund_paise: z.number().int().nonnegative().nullable(),
  requested_at: z.string(),
  decided_at: z.string().nullable(),
  decision_note: z.string().nullable(),
})
export type Action = z.infer<typeof actionSchema>

export const actionSummarySchema = actionSchema.extend({
  customer_email: z.string(),
  order_status: z.string(),
  delivered_at: z.string().nullable(),
  last_return_date: z.string().nullable(),
  within_window_when_requested: z.boolean(),
  new_size_stock: z.number().int().nullable(),
  decided_by: z
    .object({
      id: z.string(),
      email: z.string(),
      role: z.enum(["customer", "agent", "admin"]),
    })
    .nullable(),
})
export type ActionSummary = z.infer<typeof actionSummarySchema>

export const actionPageSchema = z.object({
  items: z.array(actionSummarySchema),
  total: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
})
export type ActionPage = z.infer<typeof actionPageSchema>

export type RequestFilters = {
  status: ActionStatus
  type: ActionType | null
  page: number
}

export const DEFAULT_REQUEST_FILTERS: RequestFilters = {
  status: "pending",
  type: null,
  page: 1,
}

type RawParams = Record<string, string | string[] | undefined>

function first(value: string | string[] | undefined) {
  return Array.isArray(value) ? value[0] : value
}

/** Reads queue filters from the URL. Unknown values fall back to the defaults. */
export function parseRequestFilters(params: RawParams): RequestFilters {
  const status = first(params.status)
  const type = first(params.type)
  const page = Number(first(params.page))
  return {
    status:
      ACTION_STATUSES.find((s) => s === status) ??
      DEFAULT_REQUEST_FILTERS.status,
    type: ACTION_TYPES.find((t) => t === type) ?? null,
    page: Number.isInteger(page) && page >= 1 && page <= 500 ? page : 1,
  }
}

/** The queue URL for a set of filters, leaving defaults out. */
export function requestsHref(filters: RequestFilters): string {
  const params = new URLSearchParams()
  if (filters.status !== DEFAULT_REQUEST_FILTERS.status)
    params.set("status", filters.status)
  if (filters.type) params.set("type", filters.type)
  if (filters.page > 1) params.set("page", String(filters.page))
  const query = params.toString()
  return query ? `/agent/requests?${query}` : "/agent/requests"
}

/** The API query for a set of filters. */
export function requestsQuery(filters: RequestFilters): string {
  const params = new URLSearchParams({
    status: filters.status,
    limit: String(REQUESTS_PAGE_SIZE),
    offset: String((filters.page - 1) * REQUESTS_PAGE_SIZE),
  })
  if (filters.type) params.set("type", filters.type)
  return `/actions?${params.toString()}`
}

/** One key per proposal, reused for every retry of its Confirm. */
export function newIdempotencyKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")
}
