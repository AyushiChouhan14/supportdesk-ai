import type { z } from "zod"

import { ApiError, errorFromResponse, parseJson, postJson } from "@/lib/api"
import { conversationSchema, type Conversation } from "@/lib/schemas/chat"
import { guestSessionSchema, widgetConfigSchema } from "@/lib/schemas/widget"

export const GUEST_SESSION_ENDED =
  "Your chat session has ended. Start a new chat."

export async function fetchWidgetConfig(
  widgetKey: string,
  signal?: AbortSignal
) {
  const response = await fetch(
    `/api/widget/config/${encodeURIComponent(widgetKey)}`,
    { headers: { Accept: "application/json" }, cache: "no-store", signal }
  )
  if (!response.ok) throw await errorFromResponse(response)
  return parseJson(response, widgetConfigSchema)
}

/**
 * A widget visitor who isn't signed in. The guest token is kept in memory only: closing
 * the page ends the session, and nothing is stored on the store's site.
 */
export class GuestSession {
  private token: string | null = null

  constructor(private readonly widgetKey: string) {}

  /** Starts a conversation, or reuses the guest's latest empty one. */
  startConversation = async (): Promise<Conversation> => {
    if (!this.token) await this.begin()
    try {
      return await this.request("/widget/conversations", conversationSchema, {
        method: "POST",
      })
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 401) throw error
      // The session expired: a new one is a new guest, with a new conversation.
      await this.begin()
      return await this.request("/widget/conversations", conversationSchema, {
        method: "POST",
      })
    }
  }

  request = async <T>(
    path: string,
    schema: z.ZodType<T>,
    init: RequestInit = {}
  ): Promise<T> => parseJson(await this.send(path, init), schema)

  requestNoContent = async (path: string, init: RequestInit = {}) => {
    await this.send(path, init)
  }

  stream = async (path: string, init: RequestInit = {}) => {
    const headers = new Headers(init.headers)
    headers.set("Accept", "text/event-stream")
    const response = await this.send(path, { ...init, headers })
    if (!response.body) throw new ApiError("The reply couldn't be read.", 502)
    return response.body
  }

  private async begin() {
    const response = await postJson("/widget/sessions", {
      widget_key: this.widgetKey,
    })
    if (!response.ok) throw await errorFromResponse(response)
    this.token = (await parseJson(response, guestSessionSchema)).token
  }

  private async send(path: string, init: RequestInit) {
    if (!this.token) throw new ApiError(GUEST_SESSION_ENDED, 401)
    const headers = new Headers(init.headers)
    if (!headers.has("Accept")) headers.set("Accept", "application/json")
    if (init.body !== undefined) headers.set("Content-Type", "application/json")
    headers.set("Authorization", `Bearer ${this.token}`)
    const response = await fetch(`/api${path}`, {
      ...init,
      headers,
      cache: "no-store",
    })
    if (response.status === 401) {
      this.token = null
      throw new ApiError(GUEST_SESSION_ENDED, 401)
    }
    if (!response.ok) throw await errorFromResponse(response)
    return response
  }
}
