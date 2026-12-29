import { expect, test, type Page, type Route } from "@playwright/test"

import { expectAccessible } from "./helpers"

type MockResponse = { status: number; body: unknown } | "abort"

async function mockApi(page: Page, health: MockResponse, ready: MockResponse) {
  const respond = (mock: MockResponse) => async (route: Route) => {
    if (mock === "abort") {
      await route.abort("connectionrefused")
      return
    }
    await route.fulfill({
      status: mock.status,
      contentType: "application/json",
      body: JSON.stringify(mock.body),
    })
  }
  await page.unrouteAll()
  await page.route("**/api/health", respond(health))
  await page.route("**/api/ready", respond(ready))
}

test.beforeEach(async ({ page }) => {
  await page.context().route("**/api/auth/refresh", (route) =>
    route.fulfill({
      status: 401,
      contentType: "application/json",
      body: '{"detail":"x"}',
    })
  )
})

const healthy = { status: 200, body: { status: "ok" } }
const ready = {
  status: 200,
  body: { status: "ready", checks: { database: "ok", redis: "ok" } },
}

const statusCard = (page: Page) => page.getByLabel("API status")

test("shows ready status when the API is healthy", async ({ page }) => {
  await mockApi(page, healthy, ready)
  await page.goto("/")

  await expect(
    page.getByRole("heading", { level: 1, name: "SupportDesk AI" })
  ).toBeVisible()
  const card = statusCard(page)
  await expect(card.getByText("ready", { exact: true })).toBeVisible()
  await expect(card.getByText("Database")).toBeVisible()
  await expect(card.getByText("Redis")).toBeVisible()
  await expect(card.getByRole("alert")).toHaveCount(0)
})

test("shows the loading state while checks are in flight", async ({ page }) => {
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route("**/api/health", async (route) => {
    await gate
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: '{"status":"ok"}',
    })
  })
  await page.route("**/api/ready", async (route) => {
    await gate
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(ready.body),
    })
  })

  await page.goto("/")
  await expect(statusCard(page).getByText("Checking the API…")).toBeVisible()
  release()
  await expect(
    statusCard(page).getByText("ready", { exact: true })
  ).toBeVisible()
})

test("shows not_ready with the failing dependency when /ready returns 503", async ({
  page,
}) => {
  await mockApi(page, healthy, {
    status: 503,
    body: { status: "not_ready", checks: { database: "error", redis: "ok" } },
  })
  await page.goto("/")

  const card = statusCard(page)
  await expect(card.getByText("not_ready")).toBeVisible()
  await expect(card.getByText("error", { exact: true })).toBeVisible()
})

test("shows an error state with retry when the API is unreachable", async ({
  page,
}) => {
  await mockApi(page, "abort", "abort")
  await page.goto("/")

  const alert = statusCard(page).getByRole("alert")
  await expect(alert).toContainText("Could not reach the API.")
  await expectAccessible(page)

  await mockApi(page, healthy, ready)
  await alert.getByRole("button", { name: "Retry" }).click()
  await expect(
    statusCard(page).getByText("ready", { exact: true })
  ).toBeVisible()
})

test("treats a malformed API response as an error", async ({ page }) => {
  await mockApi(page, { status: 200, body: { status: 42 } }, ready)
  await page.goto("/")

  await expect(statusCard(page).getByRole("alert")).toContainText(
    "Could not reach the API."
  )
})

test("theme toggle works from the keyboard", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" })
  await mockApi(page, healthy, ready)
  await page.goto("/")

  const toggle = page.getByRole("button", { name: "Switch to dark mode" })
  await toggle.focus()
  await expect(toggle).toBeFocused()
  await page.keyboard.press("Enter")

  await expect(page.locator("html")).toHaveClass(/dark/)
  await expect(
    page.getByRole("button", { name: "Switch to light mode" })
  ).toBeVisible()
})

test("layout fits a phone and passes accessibility checks", async ({
  page,
}) => {
  await mockApi(page, healthy, ready)
  await page.goto("/")
  await expect(
    statusCard(page).getByText("ready", { exact: true })
  ).toBeVisible()

  const overflow = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth
  )
  expect(overflow).toBeLessThanOrEqual(0)
  await expectAccessible(page)
})

test("an unknown address shows a page-not-found screen", async ({ page }) => {
  const response = await page.goto("/no-such-page")
  expect(response?.status()).toBe(404)
  await expect(
    page.getByRole("heading", { name: "Page not found" })
  ).toBeVisible()
  await page.getByRole("link", { name: "Back to home" }).focus()
  await expect(page.getByRole("link", { name: "Back to home" })).toBeFocused()
  await expectAccessible(page)
})
