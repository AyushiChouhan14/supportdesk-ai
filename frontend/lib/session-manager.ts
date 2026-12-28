import type { z } from "zod"

import { ApiError, errorFromResponse, parseJson } from "@/lib/api"
import {
  requestLogin,
  requestLogout,
  requestRefresh,
  requestSignup,
} from "@/lib/auth-api"
import type {
  LoginFormValues,
  Role,
  SignupFormValues,
  TokenResponse,
  User,
} from "@/lib/schemas/auth"

export const ROLE_REFUSED = "This account can't sign in here."

export type AuthState =
  | { status: "loading" }
  | { status: "anonymous" }
  | { status: "error"; message: string }
  | { status: "authenticated"; user: User }

const REFRESH_LOCK = "supportdesk-auth-refresh"
const CHANNEL = "supportdesk-auth"
const REFRESH_EARLY_SECONDS = 60

type ChannelMessage = { type: "signed-in" } | { type: "signed-out" }

/**
 * Holds the access token in memory only; the refresh token lives in an httpOnly cookie.
 * Refreshes are single-flight within a tab and serialised across tabs with the Web Locks
 * API, because the server treats a reused (already rotated) refresh token as theft.
 */
export class SessionManager {
  private state: AuthState = { status: "loading" }
  private accessToken: string | null = null
  private inflight: Promise<TokenResponse | null> | null = null
  private timer: ReturnType<typeof setTimeout> | undefined
  private channel: BroadcastChannel | null = null
  private listeners = new Set<() => void>()
  private onSignedOut: () => void = () => {}

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  getState = () => this.state

  start = (onSignedOut: () => void) => {
    this.onSignedOut = onSignedOut
    if (typeof BroadcastChannel !== "undefined") {
      this.channel = new BroadcastChannel(CHANNEL)
      this.channel.onmessage = (event: MessageEvent<ChannelMessage>) => {
        if (event.data.type === "signed-out") this.clear()
        if (event.data.type === "signed-in") void this.restore()
      }
    }
    if (this.state.status === "loading") void this.restore()
    return () => {
      this.channel?.close()
      this.channel = null
      clearTimeout(this.timer)
    }
  }

  /** Initial or retried session restore from the refresh cookie. */
  restore = async () => {
    if (this.state.status === "error") this.setState({ status: "loading" })
    try {
      await this.refresh()
    } catch {
      if (this.state.status !== "authenticated") {
        this.setState({
          status: "error",
          message: "We couldn't check your session.",
        })
      }
    }
  }

  /**
   * `roles` limits who may sign in here (the widget takes customers only). Anyone else
   * is signed out again on the server, without touching this tab's session state.
   */
  signIn = async (values: LoginFormValues, roles?: Role[]): Promise<User> => {
    const session = await requestLogin(values)
    if (roles && !roles.includes(session.user.role)) {
      await requestLogout().catch(() => {})
      throw new ApiError(ROLE_REFUSED, 403)
    }
    this.apply(session)
    this.broadcast({ type: "signed-in" })
    return session.user
  }

  signUp = async (values: SignupFormValues): Promise<User> => {
    const session = await requestSignup(values)
    this.apply(session)
    this.broadcast({ type: "signed-in" })
    return session.user
  }

  signOut = async () => {
    try {
      await requestLogout()
    } finally {
      this.clear()
      this.broadcast({ type: "signed-out" })
    }
  }

  /** Authenticated JSON request; refreshes once and retries if the access token expired. */
  request = async <T>(
    path: string,
    schema: z.ZodType<T>,
    init: RequestInit = {}
  ) => {
    return parseJson(await this.authorized(path, init), schema)
  }

  /** Authenticated request for endpoints that answer 204 No Content. */
  requestNoContent = async (path: string, init: RequestInit = {}) => {
    await this.authorized(path, init)
  }

  /**
   * Authenticated request for a server-sent event stream. An expired token is refreshed
   * before the stream starts; errors before it (409, 429…) throw an ApiError.
   */
  stream = async (path: string, init: RequestInit = {}) => {
    const headers = new Headers(init.headers)
    headers.set("Accept", "text/event-stream")
    const response = await this.authorized(path, { ...init, headers })
    if (!response.body) throw new ApiError("The reply couldn't be read.", 502)
    return response.body
  }

  private async authorized(path: string, init: RequestInit) {
    if (!this.accessToken && !(await this.refresh())) {
      throw new ApiError("Please sign in to continue.", 401)
    }
    let response = await this.send(path, init)
    if (response.status === 401) {
      const session = await this.refresh()
      if (!session)
        throw new ApiError("Your session has ended. Please sign in again.", 401)
      response = await this.send(path, init)
    }
    if (!response.ok) throw await errorFromResponse(response)
    return response
  }

  private send(path: string, init: RequestInit) {
    const headers = new Headers(init.headers)
    if (!headers.has("Accept")) headers.set("Accept", "application/json")
    // The browser sets the multipart boundary for FormData itself.
    if (init.body !== undefined && !(init.body instanceof FormData)) {
      headers.set("Content-Type", "application/json")
    }
    if (this.accessToken)
      headers.set("Authorization", `Bearer ${this.accessToken}`)
    return fetch(`/api${path}`, { ...init, headers, cache: "no-store" })
  }

  private refresh(): Promise<TokenResponse | null> {
    if (!this.inflight) {
      this.inflight = withRefreshLock(requestRefresh)
        .then((session) => {
          if (session) this.apply(session)
          else this.clear()
          return session
        })
        .finally(() => {
          this.inflight = null
        })
    }
    return this.inflight
  }

  private apply(session: TokenResponse) {
    this.accessToken = session.access_token
    this.setState({ status: "authenticated", user: session.user })
    clearTimeout(this.timer)
    const delaySeconds = Math.max(
      session.expires_in - REFRESH_EARLY_SECONDS,
      10
    )
    this.timer = setTimeout(() => {
      this.refresh().catch(() => {
        // Keep the current state; the next request retries the refresh.
      })
    }, delaySeconds * 1000)
  }

  private clear() {
    const wasSignedIn = this.state.status === "authenticated"
    this.accessToken = null
    clearTimeout(this.timer)
    this.setState({ status: "anonymous" })
    if (wasSignedIn) this.onSignedOut()
  }

  private setState(state: AuthState) {
    this.state = state
    for (const listener of this.listeners) listener()
  }

  private broadcast(message: ChannelMessage) {
    this.channel?.postMessage(message)
  }
}

async function withRefreshLock<T>(task: () => Promise<T>): Promise<T> {
  if (typeof navigator !== "undefined" && navigator.locks) {
    return await navigator.locks.request(REFRESH_LOCK, task)
  }
  return await task()
}
