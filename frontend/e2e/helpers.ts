import AxeBuilder from "@axe-core/playwright"
import { expect, type Page, type Route } from "@playwright/test"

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

/** One directive of the response's Content-Security-Policy, e.g. "script-src". */
export function cspDirective(
  headers: Record<string, string>,
  name: string
): string | undefined {
  const policy = headers["content-security-policy"] ?? ""
  for (const part of policy.split(";")) {
    const [directive, ...values] = part.trim().split(/\s+/)
    if (directive === name) return values.join(" ")
  }
  return undefined
}

export function frameAncestors(headers: Record<string, string>) {
  const value = cspDirective(headers, "frame-ancestors")
  return value === undefined ? undefined : `frame-ancestors ${value}`
}

/** A promise the test resolves by hand, to hold a mocked response in flight. */
export function gate() {
  let release: () => void = () => {}
  const promise = new Promise<void>((resolve) => {
    release = resolve
  })
  return { promise, release }
}

/**
 * Runs axe (WCAG 2.1 A and AA) on the page as it is now, in the light and the dark theme.
 * On phone-sized projects it also checks that nothing scrolls sideways at 360px wide.
 * Call it once the screen has settled.
 */
export async function expectAccessible(page: Page) {
  const viewport = page.viewportSize()
  if (viewport && viewport.width < 600) {
    await page.setViewportSize({ width: 360, height: viewport.height })
    const overflow = await page.evaluate(() => {
      const width = document.documentElement.clientWidth
      // Content inside a scrolling strip (like the tab row) doesn't widen the page.
      const scrolls = (element: Element) =>
        ["auto", "scroll", "hidden", "clip"].includes(
          getComputedStyle(element).overflowX
        )
      const insideScroller = (element: Element) => {
        for (let up = element.parentElement; up; up = up.parentElement)
          if (up !== document.body && scrolls(up)) return true
        return false
      }
      return [...document.querySelectorAll("body *")]
        .filter((element) => element.getBoundingClientRect().right > width + 1)
        .filter((element) => !insideScroller(element))
        .map((element) => element.outerHTML.slice(0, 120))
        .slice(0, 5)
    })
    expect(overflow, "elements wider than a 360px screen").toEqual([])
  }
  for (const scheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme: scheme })
    if (scheme === "dark")
      await expect(page.locator("html")).toHaveClass(/\bdark\b/)
    else await expect(page.locator("html")).not.toHaveClass(/\bdark\b/)
    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .analyze()
    const problems = results.violations.map((violation) => ({
      rule: violation.id,
      help: violation.help,
      nodes: violation.nodes.map((node) => node.target.join(" ")).slice(0, 5),
    }))
    expect(problems, `accessibility problems in the ${scheme} theme`).toEqual(
      []
    )
  }
  await page.emulateMedia({ colorScheme: null })
  if (viewport) await page.setViewportSize(viewport)
}
