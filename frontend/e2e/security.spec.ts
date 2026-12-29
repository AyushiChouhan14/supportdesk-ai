import { expect, test } from "@playwright/test"

import { cspDirective, json, mockSession } from "./helpers"

const KEY = "shop-widget-key-0001"

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    const seen: string[] = []
    ;(window as unknown as { cspViolations: string[] }).cspViolations = seen
    document.addEventListener("securitypolicyviolation", (event) => {
      seen.push(`${event.violatedDirective} ${event.blockedURI}`)
    })
  })
  await page.route("**/api/health", (route) =>
    json(route, 200, { status: "ok" })
  )
  await page.route("**/api/ready", (route) =>
    json(route, 200, {
      status: "ready",
      checks: { database: "ok", redis: "ok" },
    })
  )
})

test("pages send the security headers", async ({ request }) => {
  for (const path of ["/", "/login", `/widget/${KEY}`]) {
    const headers = (await request.get(path)).headers()
    expect(headers["x-content-type-options"]).toBe("nosniff")
    expect(headers["referrer-policy"]).toBe("strict-origin-when-cross-origin")
    expect(headers["permissions-policy"]).toContain("camera=()")
    expect(headers["cross-origin-opener-policy"]).toBe("same-origin")
    expect(headers["strict-transport-security"]).toContain("max-age=")
    expect(headers["x-powered-by"]).toBeUndefined()
    expect(cspDirective(headers, "object-src")).toBe("'none'")
    expect(cspDirective(headers, "base-uri")).toBe("'self'")
    expect(cspDirective(headers, "script-src")).toMatch(
      /^'self' 'nonce-[A-Za-z0-9+/=]+' 'strict-dynamic'/
    )
    expect(cspDirective(headers, "script-src")).not.toContain("'unsafe-inline'")
  }
})

test("every page gets a fresh nonce", async ({ request }) => {
  const nonces = new Set<string | undefined>()
  for (let i = 0; i < 3; i++) {
    nonces.add(
      cspDirective((await request.get("/login")).headers(), "script-src")
    )
  }
  expect(nonces.size).toBe(3)
})

for (const path of ["/", "/login", "/signup"]) {
  test(`${path} runs under the CSP without violations`, async ({ page }) => {
    await mockSession(page, null)
    const response = await page.goto(path)
    const nonce = cspDirective(response!.headers(), "script-src")?.match(
      /'nonce-([^']+)'/
    )?.[1]
    expect(nonce).toBeTruthy()

    // Interactive means React hydrated, which needs the framework's scripts to have run.
    await page.getByRole("button", { name: "Switch to dark mode" }).click()
    await expect(page.locator("html")).toHaveClass(/dark/)
    expect(
      await page.evaluate(
        () => (window as unknown as { cspViolations: string[] }).cspViolations
      )
    ).toEqual([])
  })
}

test("every script tag in the page carries that response's nonce", async ({
  request,
}) => {
  for (const path of ["/", "/login", `/widget/${KEY}`]) {
    const response = await request.get(path)
    const nonce = cspDirective(response.headers(), "script-src")?.match(
      /'nonce-([^']+)'/
    )?.[1]
    const tags = (await response.text()).match(/<script\b[^>]*>/g) ?? []
    expect(tags.length).toBeGreaterThan(0)
    for (const tag of tags) expect(tag).toContain(`nonce="${nonce}"`)
  }
})

test("injected markup cannot run script", async ({ page }) => {
  await mockSession(page, null)
  await page.goto("/login")
  // What an HTML injection would look like: an inline handler has no nonce to show.
  await page.evaluate(() => {
    document.body.insertAdjacentHTML(
      "beforeend",
      '<img src="/missing-image.png" alt="" onerror="window.injected = true">'
    )
  })
  await expect
    .poll(() =>
      page.evaluate(
        () => (window as unknown as { cspViolations: string[] }).cspViolations
      )
    )
    .toContainEqual(expect.stringMatching(/^script-src/))
  expect(
    await page.evaluate(
      () => (window as unknown as { injected?: boolean }).injected
    )
  ).toBeUndefined()
})

test("the dark theme still applies before the page paints", async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: "dark" })
  await mockSession(page, null)
  await page.goto("/login")
  await expect(page.locator("html")).toHaveClass(/dark/)
  expect(
    await page.evaluate(
      () => (window as unknown as { cspViolations: string[] }).cspViolations
    )
  ).toEqual([])
})
