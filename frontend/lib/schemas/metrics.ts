import { z } from "zod"

/** Mirrors the server (app/schemas/metrics.py). */
export const MAX_RANGE_DAYS = 92

const count = z.number().int().nonnegative()
const ms = z.number().int().nonnegative().nullable()
const outcomes = z.object({ pending: count, approved: count, rejected: count })

export const metricsSchema = z.object({
  start: z.string(),
  end: z.string(),
  questions: z.object({ total: count, signed_in: count, guest: count }),
  replies: z.object({
    documents: count,
    order_tools: count,
    not_found: count,
    sign_in: count,
    needs_person: count,
    small_talk: count,
    failed: count,
    stopped: count,
  }),
  escalation: z.object({
    conversations: count,
    escalated: count,
    rate: z.number().nullable(),
  }),
  latency: z.object({
    replies: count,
    p50_ms: ms,
    p95_ms: ms,
    first_token_p50_ms: ms,
    first_token_p95_ms: ms,
  }),
  tokens: z.object({
    prompt: count,
    completion: count,
    total: count,
    chat_replies: count,
    ticket_suggestions: count,
    guest: count,
    estimated_rows: count,
  }),
  cost: z.object({
    estimated_paise: count.nullable(),
    input_price_paise_per_million: count.nullable(),
    output_price_paise_per_million: count.nullable(),
  }),
  feedback: z.object({
    up: count,
    down: count,
    satisfaction: z.number().nullable(),
  }),
  requests: z.object({
    returns: outcomes,
    exchanges: outcomes,
    refunds_paise: count,
  }),
  guest_budget: z.object({ daily_tokens: count, used_today: count }),
  llm_budget: z.object({ daily_tokens: count.nullable(), used_today: count }),
  daily: z.array(
    z.object({
      date: z.string(),
      questions: count,
      guest_questions: count,
      escalations: count,
      tokens: count,
      p50_ms: ms,
      p95_ms: ms,
    })
  ),
})
export type Metrics = z.infer<typeof metricsSchema>
export type MetricsDay = Metrics["daily"][number]
