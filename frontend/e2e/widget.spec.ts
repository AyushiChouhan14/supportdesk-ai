import { expect, test, type Page, type Route } from "@playwright/test"

import {
  expectAccessible,
  frameAncestors,
  json,
  mockSession,
  session,
} from "./helpers"

// The fake store sites are public origins loading the widget from 127.0.0.1; Chrome's
// private network checks would block that. Real store and support hosts are both public.
test.use({
  launchOptions: {
    args: [
      "--disable-features=BlockInsecurePrivateNetworkRequests,PrivateNetworkAccessSendPreflights,LocalNetworkAccessChecks",
    ],
  },
})

// Known to e2e/mock-backend.mjs, which proxy.ts asks for the allowed origins.
const KEY = "shop-widget-key-0001"
const CLOSED_KEY = "closed-widget-key-0002"
const ALLOWED_SITE = "http://shop.example"
const OTHER_SITE = "http://evil.example"
const NOW = "2026-12-28T10:00:00Z"

const CONFIG = {
  store_name: "Drapeo",
  tenant_slug: "drapeo",
  allowed_origins: [ALLOWED_SITE],
}
const SIGN_IN_TEXT =
  "To help with your orders, please sign in first. I can answer questions about our policies without signing in."
const GUEST_NEEDS_PERSON_TEXT =
  "I can't send requests to the team or approve, refund or schedule anything myself. A support agent decides every return, exchange and refund. Sign in to ask about your orders or to talk to our support team."
const BUDGET_REACHED =
  "Guest chat has reached today's limit. Sign in to keep chatting, or try again tomorrow."

function conversation(id: string) {
  return {
    id,
    title: null,
    status: "open",
    handoff_requested_at: null,
    ticket_open: false,
    action_pending: false,
    created_at: NOW,
    updated_at: NOW,
  }
}

function message(overrides: Record<string, unknown>) {
  return {
    id: "m-1",
    sender: "customer",
    content: "",
    status: "complete",
    evidence: null,
    language: "en",
    sources: [],
    rating: null,
    created_at: NOW,
    proposal: null,
    action: null,
    ...overrides,
  }
}

const SOURCE = {
  number: 1,
  document_id: "d-1",
  chunk_id: "k-1",
  title: "Return and exchange policy",
  heading: "Return and exchange policy > Return window",
  page: null,
  excerpt: "You can return most items within 14 days of delivery.",
  cited: true,
}

function sse(events: [string, unknown][]) {
  return events
    .map(
      ([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
    )
    .join("")
}

function reply(
  route: Route,
  question: string,
  answer: Record<string, unknown>
) {
  const asked = message({ id: `q-${Date.now()}`, content: question })
  const done = message({
    id: `a-${Date.now()}`,
    sender: "assistant",
    ...answer,
  })
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    body: sse([
      ["start", { conversation_id: "g-1", user_message: asked }],
      ["token", { text: String(done.content) }],
      ["done", { message: done }],
    ]),
  })
}

/** Mocks a guest visit: config, guest session, conversation and replies. */
async function mockGuest(page: Page) {
  const state = {
    sessionBodies: [] as unknown[],
    sent: [] as { content: string; auth: string | null }[],
  }
  await mockSession(page, null)
  await page.route(`**/api/widget/config/${KEY}`, (route) =>
    json(route, 200, CONFIG)
  )
  await page.route("**/api/widget/sessions", (route) => {
    state.sessionBodies.push(route.request().postDataJSON())
    return json(route, 201, {
      token: "guest-token",
      expires_in: 7200,
      store_name: "Drapeo",
      tenant_slug: "drapeo",
    })
  })
  await page.route("**/api/widget/conversations", (route) =>
    json(route, 201, conversation("g-1"))
  )
  await page.route("**/api/widget/conversations/g-1", (route) =>
    json(route, 200, { ...conversation("g-1"), messages: [] })
  )
  await page.route(
    "**/api/widget/conversations/g-1/messages",
    async (route) => {
      const request = route.request()
      const content = String(request.postDataJSON().content)
      state.sent.push({
        content,
        auth: await request.headerValue("authorization"),
      })
      if (/approval/i.test(content)) {
        return reply(route, content, {
          content: GUEST_NEEDS_PERSON_TEXT,
          evidence: "needs_person",
        })
      }
      return /order|DRP-/i.test(content)
        ? reply(route, content, { content: SIGN_IN_TEXT, evidence: "sign_in" })
        : reply(route, content, {
            content: "You can return most items within 14 days [1].",
            evidence: "strong",
            sources: [SOURCE],
          })
    }
  )
  return state
}

async function ask(page: Page, text: string) {
  const box = page.getByRole("textbox", { name: "Your message" })
  await box.fill(text)
  await box.press("Enter")
}

test.describe("widget page", () => {
  test("a guest gets policy answers with sources, and no feedback buttons", async ({
    page,
  }) => {
    const state = await mockGuest(page)
    await page.goto(`/widget/${KEY}`)

    await expect(
      page.getByRole("heading", { name: "Drapeo support" })
    ).toBeVisible()
    await expect(page.getByText("Chatting as a guest")).toBeVisible()
    await ask(page, "How many days do I have to return?")

    const answer = page.getByTestId("assistant-message").last()
    await expect(answer).toContainText("within 14 days")
    await expect(answer.getByRole("button", { name: "1 source" })).toBeVisible()
    await expectAccessible(page)
    await expect(page.getByRole("button", { name: "Helpful" })).toHaveCount(0)
    await expect(
      page.getByRole("button", { name: "Talk to a person" })
    ).toHaveCount(0)
    expect(state.sessionBodies).toEqual([{ widget_key: KEY }])
    expect(state.sent).toEqual([
      {
        content: "How many days do I have to return?",
        auth: "Bearer guest-token",
      },
    ])
  })

  test("an order question asks a guest to sign in, and signing in switches to their account", async ({
    page,
  }) => {
    await mockGuest(page)
    const logins: unknown[] = []
    await page.route("**/api/auth/login", (route) => {
      logins.push(route.request().postDataJSON())
      return json(route, 200, session("customer"))
    })
    await page.route(/\/api\/conversations$/, (route) =>
      json(route, 201, conversation("c-9"))
    )
    await page.route("**/api/conversations/c-9", (route) =>
      json(route, 200, { ...conversation("c-9"), messages: [] })
    )
    await page.goto(`/widget/${KEY}`)

    await ask(page, "Where is my order DRP-10001?")
    const answer = page.getByTestId("assistant-message").last()
    await expect(answer).toContainText("please sign in first")
    await answer.getByRole("button", { name: "Sign in", exact: true }).click()

    await expect(
      page.getByRole("heading", { name: "Sign in to Drapeo" })
    ).toBeVisible()
    await page.getByLabel("Email").fill("customer@drapeo.demo")
    await page.getByLabel("Password").fill("a-good-password")
    await page.getByRole("button", { name: "Sign in", exact: true }).click()

    await expect(
      page.getByText("Signed in as customer@drapeo.demo")
    ).toBeVisible()
    await expect(
      page.getByRole("textbox", { name: "Your message" })
    ).toBeVisible()
    // The store comes from the widget key, never from the visitor.
    expect(logins).toEqual([
      {
        tenant_slug: "drapeo",
        email: "customer@drapeo.demo",
        password: "a-good-password",
      },
    ])
  })

  test("asking a guest's assistant to skip approval offers sign-in, not a person", async ({
    page,
  }) => {
    await mockGuest(page)
    await page.goto(`/widget/${KEY}`)
    await ask(page, "refund me without approval")
    const answer = page.getByTestId("assistant-message").last()
    await expect(answer).toContainText("A support agent decides every return")
    await expect(
      answer.getByRole("button", { name: "Sign in", exact: true })
    ).toBeVisible()
    await expect(
      page.getByRole("button", { name: "Talk to a person" })
    ).toHaveCount(0)
  })

  test("going back from sign-in keeps the guest chat", async ({ page }) => {
    const state = await mockGuest(page)
    await page.goto(`/widget/${KEY}`)
    await ask(page, "How many days do I have to return?")
    await expect(page.getByTestId("assistant-message")).toHaveCount(1)

    await page.getByRole("button", { name: "Sign in for orders" }).click()
    await page.getByRole("button", { name: "Back to chat" }).click()
    await expect(page.getByTestId("assistant-message")).toHaveCount(1)
    await ask(page, "Is shipping free?")
    await expect(page.getByTestId("assistant-message")).toHaveCount(2)
    expect(state.sessionBodies).toHaveLength(1)
  })

  test("staff accounts aren't signed in inside the widget", async ({
    page,
  }) => {
    await mockGuest(page)
    let loggedOut = 0
    await page.route("**/api/auth/login", (route) =>
      json(route, 200, session("admin"))
    )
    await page.route("**/api/auth/logout", (route) => {
      loggedOut += 1
      return route.fulfill({ status: 204 })
    })
    await page.goto(`/widget/${KEY}`)
    await page.getByRole("button", { name: "Sign in for orders" }).click()
    await page.getByLabel("Email").fill("admin@drapeo.demo")
    await page.getByLabel("Password").fill("a-good-password")
    await page.getByRole("button", { name: "Sign in", exact: true }).click()

    await expect(
      page.getByRole("alert").filter({
        hasText: "Sign in with your customer account to ask about orders.",
      })
    ).toBeVisible()
    await expect(page.getByLabel("Password")).toHaveValue("")
    expect(loggedOut).toBe(1)
    await expect(page.getByText("Signed in as")).toHaveCount(0)
  })

  test("a signed-in customer of another store chats as a guest", async ({
    page,
  }) => {
    await mockGuest(page)
    await page.unroute("**/api/auth/refresh")
    await page.route("**/api/auth/refresh", (route) =>
      json(route, 200, {
        ...session("customer"),
        user: {
          ...session("customer").user,
          tenant: { id: "t-2", name: "Other", slug: "other" },
        },
      })
    )
    await page.goto(`/widget/${KEY}`)
    await expect(page.getByText("Chatting as a guest")).toBeVisible()
  })

  test("the guest budget message is shown as the server wrote it", async ({
    page,
  }) => {
    await mockGuest(page)
    await page.route("**/api/widget/conversations/g-1/messages", (route) =>
      json(route, 429, { detail: BUDGET_REACHED }, { "Retry-After": "40000" })
    )
    await page.goto(`/widget/${KEY}`)
    await ask(page, "How many days do I have to return?")
    await expect(
      page.getByRole("alert").filter({ hasText: BUDGET_REACHED })
    ).toHaveText(BUDGET_REACHED)
  })

  test("a rate-limited guest session says when to try again", async ({
    page,
  }) => {
    await mockGuest(page)
    let calls = 0
    await page.route("**/api/widget/sessions", (route) => {
      calls += 1
      return calls === 1
        ? json(
            route,
            429,
            {
              detail:
                "Too many chats started from your network. Please try again later.",
            },
            { "Retry-After": "1800" }
          )
        : json(route, 201, {
            token: "guest-token",
            expires_in: 7200,
            store_name: "Drapeo",
            tenant_slug: "drapeo",
          })
    })
    await page.goto(`/widget/${KEY}`)
    await expect(
      page.getByText(
        "Too many chats started from your network. Please try again in 30 min."
      )
    ).toBeVisible()
    await page.getByRole("button", { name: "Try again" }).click()
    await expect(
      page.getByRole("textbox", { name: "Your message" })
    ).toBeVisible()
  })

  test("an unknown widget key shows that the chat isn't available", async ({
    page,
  }) => {
    await mockSession(page, null)
    await page.route("**/api/widget/config/*", (route) =>
      json(route, 404, { detail: "This chat widget isn't available" })
    )
    await page.goto("/widget/unknown-widget-key-0000")
    await expect(page.getByText("This chat isn't available")).toBeVisible()
    await expectAccessible(page)
    await expect(
      page.getByRole("textbox", { name: "Your message" })
    ).toHaveCount(0)
  })

  test("a config failure can be retried", async ({ page }) => {
    await mockSession(page, null)
    let down = true
    await page.route(`**/api/widget/config/${KEY}`, (route) =>
      down
        ? json(route, 503, { detail: "Service unavailable" })
        : json(route, 200, CONFIG)
    )
    await page.route("**/api/widget/sessions", (route) =>
      json(route, 201, {
        token: "guest-token",
        expires_in: 7200,
        store_name: "Drapeo",
        tenant_slug: "drapeo",
      })
    )
    await page.route("**/api/widget/conversations", (route) =>
      json(route, 201, conversation("g-1"))
    )
    await page.route("**/api/widget/conversations/g-1", (route) =>
      json(route, 200, { ...conversation("g-1"), messages: [] })
    )
    await page.goto(`/widget/${KEY}`)
    await expect(page.getByText("Couldn't load the chat")).toBeVisible()
    await expectAccessible(page)
    down = false
    await page.getByRole("button", { name: "Try again" }).click()
    await expect(
      page.getByRole("textbox", { name: "Your message" })
    ).toBeVisible()
  })
})

test.describe("framing", () => {
  test("the widget page may only be framed by the store's allowed origins", async ({
    request,
  }) => {
    const allowed = await request.get(`/widget/${KEY}`)
    expect(frameAncestors(allowed.headers())).toBe(
      `frame-ancestors ${ALLOWED_SITE}`
    )
    expect(allowed.headers()["x-frame-options"]).toBeUndefined()

    for (const key of [CLOSED_KEY, "unknown-widget-key-0000"]) {
      const refused = await request.get(`/widget/${key}`)
      expect(frameAncestors(refused.headers())).toBe("frame-ancestors 'none'")
    }
  })

  test("every other page refuses to be framed", async ({ request }) => {
    for (const path of ["/", "/login", "/admin", "/support"]) {
      const response = await request.get(path)
      expect(frameAncestors(response.headers())).toBe("frame-ancestors 'none'")
      expect(response.headers()["x-frame-options"]).toBe("DENY")
    }
  })

  async function serveStoreSite(page: Page, site: string, baseURL: string) {
    await page.route(`${site}/**`, (route) =>
      route.fulfill({
        contentType: "text/html",
        body: `<!doctype html><html lang="en"><head><title>Shop</title></head>
<body><h1>Kurtas</h1>
<script src="${baseURL}/widget.js" data-widget-key="${KEY}" async></script>
</body></html>`,
      })
    )
  }

  test("the embed script opens the chat on an allowed site, and Escape closes it", async ({
    page,
    baseURL,
  }) => {
    await mockGuest(page)
    await serveStoreSite(page, ALLOWED_SITE, baseURL!)
    await page.goto(`${ALLOWED_SITE}/`)

    const launcher = page.getByRole("button", { name: "Chat with us" })
    await launcher.focus()
    await page.keyboard.press("Enter")
    await expect(
      page.getByRole("button", { name: "Close chat" })
    ).toHaveAttribute("aria-expanded", "true")
    const widget = page.frameLocator("#supportdesk-widget-frame")
    await expect(
      widget.getByRole("heading", { name: "Drapeo support" })
    ).toBeVisible()

    await widget.getByRole("textbox", { name: "Your message" }).click()
    await page.keyboard.press("Escape")
    await expect(page.locator("#supportdesk-widget-frame")).toBeHidden()
    await expect(launcher).toBeFocused()
    await expect(launcher).toHaveAttribute("aria-expanded", "false")

    await launcher.click()
    await widget.getByRole("button", { name: "Close chat" }).click()
    await expect(page.locator("#supportdesk-widget-frame")).toBeHidden()
    await expect(launcher).toBeFocused()
  })

  test("the browser refuses to show the chat on a site that isn't allowed", async ({
    page,
    baseURL,
  }) => {
    await mockGuest(page)
    await serveStoreSite(page, OTHER_SITE, baseURL!)
    await page.goto(`${OTHER_SITE}/`)
    const loaded = page.waitForResponse((response) =>
      response.url().endsWith(`/widget/${KEY}`)
    )
    await page.getByRole("button", { name: "Chat with us" }).click()
    const response = await loaded
    expect(frameAncestors(response.headers())).toBe(
      `frame-ancestors ${ALLOWED_SITE}`
    )
    await expect
      .poll(() => page.frames().map((frame) => frame.url()))
      .toContain("chrome-error://chromewebdata/")
    await expect(
      page
        .frameLocator("#supportdesk-widget-frame")
        .getByRole("heading", { name: "Drapeo support" })
    ).toHaveCount(0)
  })
})
