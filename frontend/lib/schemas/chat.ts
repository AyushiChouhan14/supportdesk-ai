import { z } from "zod"

import { messageActionSchema, proposalSchema } from "@/lib/schemas/actions"

/** Mirrors the server's limit (app/core/chat.py). */
export const MAX_MESSAGE_CHARS = 2000

const CONTROL_CHARS = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g

/**
 * Text as the server accepts it (app/core/text.py refuses control characters such as
 * NUL, which can arrive in pasted text), trimmed.
 */
export function cleanMessage(text: string): string {
  return text.replace(CONTROL_CHARS, "").trim()
}

export const sourceSchema = z.object({
  number: z.number().int().positive(),
  document_id: z.string(),
  chunk_id: z.string(),
  title: z.string(),
  heading: z.string().nullable(),
  page: z.number().int().nullable(),
  excerpt: z.string(),
  cited: z.boolean(),
})
export type Source = z.infer<typeof sourceSchema>

/**
 * `sign_in`: a widget guest asked about an order and was asked to sign in.
 * `needs_person`: only a person can help (skipping approval, or an action the assistant
 * can't take); offers Talk to a person, or sign-in for guests. No ticket is opened.
 */
export const evidenceSchema = z.enum([
  "strong",
  "weak",
  "none",
  "tools",
  "sign_in",
  "needs_person",
])
export type Evidence = z.infer<typeof evidenceSchema>

export const ratingSchema = z.enum(["up", "down"])
export type Rating = z.infer<typeof ratingSchema>

export const messageSchema = z.object({
  id: z.string(),
  sender: z.enum(["customer", "assistant", "agent"]),
  content: z.string(),
  status: z.enum(["complete", "stopped", "failed"]),
  evidence: evidenceSchema.nullable(),
  language: z.enum(["en", "hi", "hinglish"]).nullable(),
  sources: z.array(sourceSchema),
  rating: ratingSchema.nullable(),
  created_at: z.string(),
  /** A return or exchange the customer can confirm (assistant replies only). */
  proposal: proposalSchema.nullable().default(null),
  /** The request the customer confirmed from this reply's proposal. */
  action: messageActionSchema.nullable().default(null),
})
export type ChatMessage = z.infer<typeof messageSchema>

export const conversationSchema = z.object({
  id: z.string(),
  title: z.string().nullable(),
  status: z.enum(["open", "handoff_requested"]),
  handoff_requested_at: z.string().nullable(),
  /** A person from the support team will reply here. */
  ticket_open: z.boolean(),
  /** A confirmed return or exchange is waiting for the support team. */
  action_pending: z.boolean().default(false),
  created_at: z.string(),
  updated_at: z.string(),
})
export type Conversation = z.infer<typeof conversationSchema>

export const conversationListSchema = z.array(conversationSchema)

export const conversationDetailSchema = conversationSchema.extend({
  messages: z.array(messageSchema),
})
export type ConversationDetail = z.infer<typeof conversationDetailSchema>

export const feedbackSchema = z.object({
  message_id: z.string(),
  rating: ratingSchema,
})

export const chatEventSchema = z.discriminatedUnion("event", [
  z.object({
    event: z.literal("start"),
    data: z.object({
      conversation_id: z.string(),
      user_message: messageSchema,
    }),
  }),
  z.object({
    event: z.literal("sources"),
    data: z.object({
      evidence: evidenceSchema,
      sources: z.array(sourceSchema),
    }),
  }),
  z.object({
    event: z.literal("token"),
    data: z.object({ text: z.string() }),
  }),
  z.object({
    event: z.literal("done"),
    data: z.object({ message: messageSchema }),
  }),
  z.object({
    event: z.literal("error"),
    data: z.object({ detail: z.string(), message: messageSchema.nullable() }),
  }),
])
export type ChatEvent = z.infer<typeof chatEventSchema>

const CITATION = /\[(\d{1,2})\]|【\s{0,2}(\d{1,2})\s{0,2}】/g
const BOLD = /\*{2,}/g

/**
 * Splits a reply into text and citation markers such as [1] or [2][3]. The server
 * already turns 【1】 into [1] and removes markdown bold; replies saved before it did
 * are tidied the same way here.
 */
export function splitCitations(
  text: string
): ({ kind: "text"; text: string } | { kind: "cite"; number: number })[] {
  const parts: (
    { kind: "text"; text: string } | { kind: "cite"; number: number }
  )[] = []
  const pushText = (value: string) => {
    const plain = value.replace(BOLD, "")
    if (plain) parts.push({ kind: "text", text: plain })
  }
  let last = 0
  for (const match of text.matchAll(CITATION)) {
    const index = match.index ?? 0
    if (index > last) pushText(text.slice(last, index))
    parts.push({ kind: "cite", number: Number(match[1] ?? match[2]) })
    last = index + match[0].length
  }
  if (last < text.length) pushText(text.slice(last))
  return parts
}
