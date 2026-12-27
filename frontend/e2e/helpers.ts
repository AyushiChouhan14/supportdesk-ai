import type { Page, Route } from "@playwright/test"

export type Role = "customer" | "agent" | "admin"

export const tenant = { id: "t-1", name: "Drapeo", slug: "drapeo" }

export function session(role: Role, accessToken = `access-${role}`) {
  return {
    access_token: accessToken,
    token_type: "bearer",
    expires_in: 900,
    user: { id: `u-${role}`, email: `${role}@drapeo.demo`, role, tenant },
  }
}

export function json(
  route: Route,
  status: number,
  body: unknown,
  headers: Record<string, string> = {}
) {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers,
    body: JSON.stringify(body),
  })
}

/** Mocks the refresh endpoint. `current` is read on every call so tests can change it. */
export async function mockSession(page: Page, initial: Role | null) {
  const state = { current: initial, refreshCalls: 0 }
  await page.route("**/api/auth/refresh", (route) => {
    state.refreshCalls += 1
    return state.current
      ? json(route, 200, session(state.current))
      : json(route, 401, {
          detail: "Your session has ended. Please sign in again.",
        })
  })
  return state
}

/** A promise the test resolves by hand, to hold a mocked response in flight. */
export function gate() {
  let release: () => void = () => {}
  const promise = new Promise<void>((resolve) => {
    release = resolve
  })
  return { promise, release }
}
