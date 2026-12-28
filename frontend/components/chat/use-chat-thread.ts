"use client"

import { useQuery, useQueryClient, type QueryKey } from "@tanstack/react-query"
import { useEffect, useMemo, useRef, useState } from "react"
import type { z } from "zod"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { ApiError } from "@/lib/api"
import { actionSchema, newIdempotencyKey } from "@/lib/schemas/actions"
import {
  chatEventSchema,
  conversationDetailSchema,
  conversationSchema,
  feedbackSchema,
  type ChatEvent,
  type ChatMessage,
  type ConversationDetail,
  type Rating,
  type Source,
} from "@/lib/schemas/chat"
import { readEventStream } from "@/lib/sse"
import type { User } from "@/lib/schemas/auth"

/** The reply being streamed, before the server sends the saved message. */
export type LiveReply = {
  /** The customer's text until the server confirms it with `start`. */
  pendingQuestion: string | null
  /** A retry: the latest reply is about to be replaced, so it's hidden meanwhile. */
  replacing: boolean
  started: boolean
  text: string
  sources: Source[]
}

const SETTLE_ATTEMPTS = 6
const SETTLE_DELAY_MS = 400
/** How often to check for a support agent's reply while a ticket is open. */
export const AGENT_POLL_MS = 5000

export function conversationsKey(user: User) {
  return ["tenant", user.tenant.id, "user", user.id, "conversations"] as const
}

/** Who is chatting and how their requests are sent: a signed-in customer or a guest. */
export type ChatClient = {
  /** Query key for this person's conversation list; threads are cached under it. */
  scope: QueryKey
  /** "/conversations" for customers, "/widget/conversations" for widget guests. */
  basePath: string
  /** Guests get no ratings, no handoff and no order requests. */
  guest: boolean
  request: <T>(
    path: string,
    schema: z.ZodType<T>,
    init?: RequestInit
  ) => Promise<T>
  requestNoContent: (path: string, init?: RequestInit) => Promise<void>
  stream: (
    path: string,
    init?: RequestInit
  ) => Promise<ReadableStream<Uint8Array>>
}

export function useCustomerChatClient(): ChatClient {
  const user = useCurrentUser()
  const { request, requestNoContent, stream } = useAuth()
  return useMemo(
    () => ({
      scope: conversationsKey(user),
      basePath: "/conversations",
      guest: false,
      request,
      requestNoContent,
      stream,
    }),
    [user, request, requestNoContent, stream]
  )
}

function errorText(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback
}

/** Adds the confirmed question; on retry it's already there and later replies go. */
function withQuestion(messages: ChatMessage[], question: ChatMessage) {
  const index = messages.findIndex((m) => m.id === question.id)
  return index === -1 ? [...messages, question] : messages.slice(0, index + 1)
}

export function useChatThread(conversationId: string, client: ChatClient) {
  const { request, requestNoContent, stream } = client
  const queryClient = useQueryClient()
  const key = [...client.scope, conversationId]
  const path = `${client.basePath}/${encodeURIComponent(conversationId)}`

  const [live, setLiveState] = useState<LiveReply | null>(null)

  const thread = useQuery({
    queryKey: key,
    queryFn: () => request(path, conversationDetailSchema),
    retry: false,
    // While a person is handling the chat or deciding a request, check for their reply.
    // Not during a stream, which owns the cached thread until it ends.
    refetchInterval: (query) =>
      (query.state.data?.ticket_open || query.state.data?.action_pending) &&
      live === null
        ? AGENT_POLL_MS
        : false,
  })

  /** One idempotency key per proposal, so a double click or a retry sends it once. */
  const confirmKeys = useRef(new Map<string, string>())
  const liveRef = useRef<LiveReply | null>(null)
  const [error, setError] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  const placeholders = useRef(0)

  const setLive = (next: LiveReply | null) => {
    liveRef.current = next
    setLiveState(next)
  }
  const patchLive = (patch: Partial<LiveReply>) => {
    if (liveRef.current) setLive({ ...liveRef.current, ...patch })
  }
  const updateThread = (
    change: (thread: ConversationDetail) => ConversationDetail
  ) =>
    queryClient.setQueryData<ConversationDetail>(key, (current) =>
      current ? change(current) : current
    )
  const refreshList = () =>
    void queryClient.invalidateQueries({ queryKey: client.scope, exact: true })

  // Leaving the page stops the reply; the server keeps what was written so far.
  useEffect(() => () => controller.current?.abort(), [])

  function apply(event: ChatEvent) {
    switch (event.event) {
      case "start": {
        const question = event.data.user_message
        updateThread((t) => ({
          ...t,
          title: t.title ?? question.content.slice(0, 80),
          messages: withQuestion(t.messages, question),
        }))
        patchLive({ pendingQuestion: null, started: true })
        break
      }
      case "sources":
        patchLive({ sources: event.data.sources })
        break
      case "token":
        patchLive({ text: (liveRef.current?.text ?? "") + event.data.text })
        break
      case "done": {
        const reply = event.data.message
        updateThread((t) => ({ ...t, messages: [...t.messages, reply] }))
        setLive(null)
        break
      }
      case "error": {
        const failed = event.data.message
        if (failed) {
          updateThread((t) => ({ ...t, messages: [...t.messages, failed] }))
        }
        setError(event.data.detail)
        setLive(null)
        break
      }
    }
  }

  /** Streams a reply. Resolves false if the server refused before streaming started. */
  async function run(
    target: string,
    init: RequestInit,
    question: string | null
  ): Promise<boolean> {
    if (controller.current) return false
    const abort = new AbortController()
    controller.current = abort
    // A poll landing mid-stream would overwrite the question the stream just added.
    void queryClient.cancelQueries({ queryKey: key, exact: true })
    setError(null)
    setLive({
      pendingQuestion: question,
      replacing: question === null,
      started: false,
      text: "",
      sources: [],
    })
    try {
      let body: ReadableStream<Uint8Array>
      try {
        body = await stream(target, { ...init, signal: abort.signal })
      } catch (cause) {
        if (abort.signal.aborted) return true
        setLive(null)
        setError(
          errorText(cause, "Couldn't send your message. Please try again.")
        )
        return false
      }
      for await (const raw of readEventStream(body)) {
        let data: unknown
        try {
          data = JSON.parse(raw.data)
        } catch {
          continue
        }
        const parsed = chatEventSchema.safeParse({ event: raw.event, data })
        if (parsed.success) apply(parsed.data)
      }
      if (liveRef.current) {
        // The stream ended without `done`: show whatever the server saved.
        setLive(null)
        setError("The reply was cut off. You can retry it.")
        void queryClient.invalidateQueries({ queryKey: key, exact: true })
      } else {
        void refreshStatus()
      }
      return true
    } catch {
      if (abort.signal.aborted) return true
      setLive(null)
      setError("The connection dropped. You can retry the reply.")
      void queryClient.invalidateQueries({ queryKey: key, exact: true })
      return true
    } finally {
      if (controller.current === abort) controller.current = null
      refreshList()
    }
  }

  /** A reply can pass the chat to the support team; the stream doesn't say so. */
  async function refreshStatus() {
    try {
      const saved = await request(path, conversationSchema)
      if (controller.current) return
      updateThread((t) => ({
        ...t,
        status: saved.status,
        handoff_requested_at: saved.handoff_requested_at,
        ticket_open: saved.ticket_open,
        action_pending: saved.action_pending,
      }))
    } catch {
      // The next poll or a reload shows it.
    }
  }

  const send = (content: string) =>
    run(
      `${path}/messages`,
      { method: "POST", body: JSON.stringify({ content }) },
      content
    )

  const retry = () => run(`${path}/retry`, { method: "POST" }, null)

  /** Stops the reply. The server saves the partial text as a stopped reply. */
  function stop() {
    const current = liveRef.current
    if (!controller.current) return
    controller.current.abort()
    controller.current = null
    setLive(null)
    if (current?.started) {
      placeholders.current += 1
      const partial: ChatMessage = {
        id: `local-stopped-${placeholders.current}`,
        sender: "assistant",
        content: current.text,
        status: "stopped",
        evidence: null,
        language: null,
        sources: current.sources,
        rating: null,
        created_at: new Date().toISOString(),
        proposal: null,
        action: null,
      }
      updateThread((t) => ({ ...t, messages: [...t.messages, partial] }))
    }
    void settleAfterStop()
  }

  /** Swaps the local placeholder for the saved reply once the server has stored it. */
  async function settleAfterStop() {
    for (let attempt = 0; attempt < SETTLE_ATTEMPTS; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, SETTLE_DELAY_MS))
      if (controller.current) return // a new reply started; it owns the cache now
      try {
        const saved = await request(path, conversationDetailSchema)
        if (controller.current) return
        const last = saved.messages.at(-1)
        if (last?.sender === "assistant" || attempt === SETTLE_ATTEMPTS - 1) {
          queryClient.setQueryData(key, saved)
          return
        }
      } catch {
        // Keep the placeholder; the next attempt or a reload shows the saved state.
      }
    }
  }

  async function rate(message: ChatMessage, rating: Rating | null) {
    const previous = message.rating
    const setRating = (value: Rating | null) =>
      updateThread((t) => ({
        ...t,
        messages: t.messages.map((m) =>
          m.id === message.id ? { ...m, rating: value } : m
        ),
      }))
    setRating(rating)
    const feedbackPath = `/messages/${encodeURIComponent(message.id)}/feedback`
    try {
      if (rating === null) {
        await requestNoContent(feedbackPath, { method: "DELETE" })
      } else {
        await request(feedbackPath, feedbackSchema, {
          method: "PUT",
          body: JSON.stringify({ rating }),
        })
      }
    } catch (cause) {
      setRating(previous)
      throw new Error(errorText(cause, "Couldn't save your feedback."))
    }
  }

  /** Sends the return or exchange the assistant proposed on this reply. */
  async function confirmRequest(message: ChatMessage) {
    let idempotencyKey = confirmKeys.current.get(message.id)
    if (!idempotencyKey) {
      idempotencyKey = newIdempotencyKey()
      confirmKeys.current.set(message.id, idempotencyKey)
    }
    try {
      const created = await request("/actions", actionSchema, {
        method: "POST",
        headers: { "Idempotency-Key": idempotencyKey },
        body: JSON.stringify({ message_id: message.id }),
      })
      updateThread((t) => ({
        ...t,
        action_pending: t.action_pending || created.status === "pending",
        messages: t.messages.map((m) =>
          m.id === message.id
            ? {
                ...m,
                action: {
                  id: created.id,
                  type: created.type,
                  status: created.status,
                  decision_note: created.decision_note,
                  requested_at: created.requested_at,
                  decided_at: created.decided_at,
                },
              }
            : m
        ),
      }))
    } catch (cause) {
      // Refused (already requested, no longer eligible): show the server's current view.
      if (cause instanceof ApiError && cause.status < 500) {
        void queryClient.invalidateQueries({ queryKey: key, exact: true })
      }
      throw new Error(
        errorText(cause, "Couldn't send your request. Please try again.")
      )
    }
  }

  async function requestPerson() {
    const updated = await request(`${path}/handoff`, conversationSchema, {
      method: "POST",
    })
    updateThread((t) => ({ ...t, ...updated }))
    refreshList()
  }

  return {
    thread,
    live,
    error,
    busy: live !== null,
    send,
    retry,
    stop,
    rate,
    confirmRequest,
    requestPerson,
    dismissError: () => setError(null),
  }
}
