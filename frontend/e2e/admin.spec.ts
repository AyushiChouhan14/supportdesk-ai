import { expect, test, type Page } from "@playwright/test"

import { expectAccessible, gate, json, mockSession } from "./helpers"

const METRICS = /\/api\/admin\/metrics(\?.*)?$/
const WIDGET = /\/api\/admin\/widget$/

function metrics(overrides: Record<string, unknown> = {}) {
  return {
    start: "2026-12-01",
    end: "2026-12-03",
    questions: { total: 42, signed_in: 30, guest: 12 },
    replies: {
      documents: 20,
      order_tools: 8,
      not_found: 5,
      sign_in: 3,
      needs_person: 2,
      small_talk: 4,
      failed: 1,
      stopped: 1,
    },
    escalation: { conversations: 20, escalated: 3, rate: 0.15 },
    latency: {
      replies: 40,
      p50_ms: 850,
      p95_ms: 2300,
      first_token_p50_ms: 400,
      first_token_p95_ms: 900,
    },
    tokens: {
      prompt: 50_000,
      completion: 4_000,
      total: 54_000,
      chat_replies: 50_000,
      ticket_suggestions: 4_000,
      guest: 9_000,
      estimated_rows: 1,
    },
    cost: {
      estimated_paise: 1234,
      input_price_paise_per_million: 15_000,
      output_price_paise_per_million: 60_000,
    },
    feedback: { up: 9, down: 1, satisfaction: 0.9 },
    requests: {
      returns: { pending: 2, approved: 3, rejected: 1 },
      exchanges: { pending: 1, approved: 0, rejected: 0 },
      refunds_paise: 449_700,
    },
    guest_budget: { daily_tokens: 200_000, used_today: 50_000 },
    llm_budget: { daily_tokens: 500_000, used_today: 125_000 },
    daily: [
      {
        date: "2026-12-01",
        questions: 10,
        guest_questions: 2,
        escalations: 1,
        tokens: 12_000,
        p50_ms: 800,
        p95_ms: 2000,
      },
      {
        date: "2026-12-02",
        questions: 20,
        guest_questions: 6,
        escalations: 2,
        tokens: 30_000,
        p50_ms: 900,
        p95_ms: 2500,
      },
      {
        date: "2026-12-03",
        questions: 12,
        guest_questions: 4,
        escalations: 0,
        tokens: 12_000,
        p50_ms: null,
        p95_ms: null,
      },
    ],
    ...overrides,
  }
}

const EMPTY = metrics({
  questions: { total: 0, signed_in: 0, guest: 0 },
  replies: {
    documents: 0,
    order_tools: 0,
    not_found: 0,
    sign_in: 0,
    needs_person: 0,
    small_talk: 0,
    failed: 0,
    stopped: 0,
  },
  escalation: { conversations: 0, escalated: 0, rate: null },
  latency: {
    replies: 0,
    p50_ms: null,
    p95_ms: null,
    first_token_p50_ms: null,
    first_token_p95_ms: null,
  },
  tokens: {
    prompt: 0,
    completion: 0,
    total: 0,
    chat_replies: 0,
    ticket_suggestions: 0,
    guest: 0,
    estimated_rows: 0,
  },
  cost: {
    estimated_paise: null,
    input_price_paise_per_million: null,
    output_price_paise_per_million: null,
  },
  feedback: { up: 0, down: 0, satisfaction: null },
  requests: {
    returns: { pending: 0, approved: 0, rejected: 0 },
    exchanges: { pending: 0, approved: 0, rejected: 0 },
    refunds_paise: 0,
  },
  guest_budget: { daily_tokens: 200_000, used_today: 0 },
  llm_budget: { daily_tokens: null, used_today: 0 },
  daily: [
    {
      date: "2026-12-01",
      questions: 0,
      guest_questions: 0,
      escalations: 0,
      tokens: 0,
      p50_ms: null,
      p95_ms: null,
    },
  ],
})

async function mockMetrics(page: Page, body: unknown = metrics()) {
  const asked: URL[] = []
  await page.route(METRICS, (route) => {
    asked.push(new URL(route.request().url()))
    return json(route, 200, body)
  })
  return asked
}

test.describe("admin dashboard", () => {
  test("shows the store's metrics, with charts and a table", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const asked = await mockMetrics(page)
    await page.goto("/admin")

    await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible()
    const summary = page.getByRole("region", { name: "Summary" })
    await expect(summary.getByText("42", { exact: true })).toBeVisible()
    await expect(summary.getByText("12 from widget guests")).toBeVisible()
    await expect(summary.getByText("15%")).toBeVisible()
    await expect(summary.getByText("850 ms / 2.3 s")).toBeVisible()
    await expect(summary.getByText("90%")).toBeVisible()
    await expect(summary.getByText("₹12.34")).toBeVisible()
    await expect(summary.getByText("₹4,497")).toBeVisible()
    await expect(
      page.getByRole("progressbar", { name: "Guest token budget used today" })
    ).toHaveAttribute("aria-valuenow", "50000")
    await expect(
      page.getByRole("progressbar", { name: "Store token budget used today" })
    ).toHaveAttribute("aria-valuenow", "125000")
    await expect(summary.getByText("1,25,000 of 5,00,000 tokens")).toBeVisible()
    await expect(
      page.getByRole("img", { name: /^Questions per day\./ })
    ).toBeVisible()

    await page.getByText("Daily numbers as a table").click()
    const table = page.getByRole("table", { name: "Metrics per day" })
    await expect(table.getByRole("row")).toHaveCount(4)
    await expect(table.getByRole("row").nth(2)).toContainText("2 Dec 2026")

    // The default range is the last 30 store days.
    expect(asked).toHaveLength(1)
    const start = asked[0].searchParams.get("start")!
    const end = asked[0].searchParams.get("end")!
    const days = (Date.parse(end) - Date.parse(start)) / 86_400_000 + 1
    expect(days).toBe(30)
  })

  test("quick ranges and a custom range ask for those days", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const asked = await mockMetrics(page)
    await page.goto("/admin")
    await expect(page.getByRole("button", { name: "30 days" })).toHaveAttribute(
      "aria-pressed",
      "true"
    )

    await page.getByRole("button", { name: "7 days" }).click()
    await expect(page).toHaveURL(/range=7d/)
    await expect.poll(() => asked.length).toBe(2)
    const week = asked[1]
    expect(
      (Date.parse(week.searchParams.get("end")!) -
        Date.parse(week.searchParams.get("start")!)) /
        86_400_000 +
        1
    ).toBe(7)

    await page.getByLabel("From", { exact: true }).fill("2026-11-01")
    await page.getByLabel("To", { exact: true }).fill("2026-11-15")
    await page.getByRole("button", { name: "Apply" }).click()
    await expect(page).toHaveURL(/start=2026-11-01&end=2026-11-15/)
    await expect
      .poll(() => asked.at(-1)?.search)
      .toBe("?start=2026-11-01&end=2026-11-15")
  })

  test("a range that's too long or backwards can't be applied", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    await mockMetrics(page)
    await page.goto("/admin")
    await page.getByLabel("From", { exact: true }).fill("2026-01-01")
    await page.getByLabel("To", { exact: true }).fill("2026-06-01")
    await expect(
      page.getByRole("alert").filter({ hasText: "at most 92 days" })
    ).toBeVisible()
    await expect(page.getByRole("button", { name: "Apply" })).toBeDisabled()
    await page.getByLabel("From", { exact: true }).fill("2026-06-02")
    await expect(
      page.getByRole("alert").filter({ hasText: "on or before" })
    ).toBeVisible()
  })

  test("shows a loading state, then an empty state for a quiet range", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const hold = gate()
    await page.route(METRICS, async (route) => {
      await hold.promise
      return json(route, 200, EMPTY)
    })
    await page.goto("/admin")
    await expect(page.getByText("Loading metrics…")).toBeVisible()
    hold.release()
    await expect(page.getByText("No activity in this range")).toBeVisible()
    await expectAccessible(page)
    await expect(
      page.getByText("Set LLM prices to see an estimate")
    ).toBeVisible()
    await expect(page.getByText("No limit")).toBeVisible()
    await expect(
      page.getByRole("progressbar", { name: "Store token budget used today" })
    ).toHaveCount(0)
  })

  test("shows an error with retry", async ({ page }) => {
    await mockSession(page, "admin")
    let down = true
    await page.route(METRICS, (route) =>
      down
        ? json(route, 500, { detail: "Internal Server Error" })
        : json(route, 200, metrics())
    )
    await page.goto("/admin")
    await expect(page.getByText("Couldn't load metrics")).toBeVisible()
    await expectAccessible(page)
    down = false
    await page.getByRole("button", { name: "Try again" }).click()
    await expect(page.getByText("12 from widget guests")).toBeVisible()
  })

  test("fits a phone and passes accessibility checks", async ({ page }) => {
    await mockSession(page, "admin")
    await mockMetrics(page)
    await page.goto("/admin")
    await expect(page.getByText("12 from widget guests")).toBeVisible()
    const overflow = await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth
    )
    expect(overflow).toBeLessThanOrEqual(0)
    await expectAccessible(page)
  })
})

test.describe("widget settings", () => {
  const SETTINGS = {
    widget_key: "shop-widget-key-0001",
    allowed_origins: ["https://shop.drapeo.example"],
    max_origins: 20,
  }

  test("admins see the key and embed code, and save allowed sites", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const saved: unknown[] = []
    await page.route(WIDGET, (route) => {
      const request = route.request()
      if (request.method() === "PUT") {
        saved.push(request.postDataJSON())
        return json(route, 200, {
          ...SETTINGS,
          allowed_origins: [
            "https://shop.drapeo.example",
            "http://localhost:8080",
          ],
        })
      }
      return json(route, 200, SETTINGS)
    })
    await page.goto("/admin/widget")

    await expect(
      page.getByRole("heading", { name: "Chat widget" })
    ).toBeVisible()
    await expect(page.getByLabel("Public widget key")).toHaveValue(
      SETTINGS.widget_key
    )
    await expect(page.locator("pre code")).toContainText(
      `/widget.js" data-widget-key="${SETTINGS.widget_key}" async></script>`
    )

    await page.getByLabel("Add an origin").fill("http://localhost:8080")
    await page.getByLabel("Add an origin").press("Enter")
    await page.getByRole("button", { name: "Save" }).click()
    await expect(
      page.getByText("Saved. New pages load with these sites allowed.")
    ).toBeVisible()
    expect(saved).toEqual([
      {
        allowed_origins: [
          "https://shop.drapeo.example",
          "http://localhost:8080",
        ],
      },
    ])
    await expect(
      page.getByRole("list", { name: "Allowed origins" }).getByRole("listitem")
    ).toHaveCount(2)
  })

  test("the server's reason for refusing an origin is shown", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    await page.route(WIDGET, (route) =>
      route.request().method() === "PUT"
        ? json(route, 422, {
            detail: [
              {
                msg: "Value error, https://evil.example/path must be an origin only, without a path",
              },
            ],
          })
        : json(route, 200, SETTINGS)
    )
    await page.goto("/admin/widget")
    await page.getByLabel("Add an origin").fill("https://evil.example/path")
    await page.getByRole("button", { name: "Add" }).click()
    await page.getByRole("button", { name: "Save" }).click()
    await expect(
      page.getByRole("alert").filter({
        hasText:
          "https://evil.example/path must be an origin only, without a path",
      })
    ).toBeVisible()
    await expect(page.getByText("Value error")).toHaveCount(0)

    await page.getByRole("button", { name: "Undo changes" }).click()
    await expect(
      page.getByRole("list", { name: "Allowed origins" }).getByRole("listitem")
    ).toHaveCount(1)
  })

  test("removing every site shows that the widget can't be embedded", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    await page.route(WIDGET, (route) => json(route, 200, SETTINGS))
    await page.goto("/admin/widget")
    await page
      .getByRole("button", { name: "Remove https://shop.drapeo.example" })
      .click()
    await expect(page.getByText("No sites allowed yet")).toBeVisible()
    await expectAccessible(page)
  })

  test("shows loading and error states", async ({ page }) => {
    await mockSession(page, "admin")
    const hold = gate()
    await page.route(WIDGET, async (route) => {
      await hold.promise
      return json(route, 500, { detail: "Internal Server Error" })
    })
    await page.goto("/admin/widget")
    await expect(page.getByText("Loading widget settings…")).toBeVisible()
    hold.release()
    await expect(page.getByText("Couldn't load widget settings")).toBeVisible()
    await expectAccessible(page)
  })
})
