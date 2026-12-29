import { expect, test, type Page, type Route } from "@playwright/test"

import { expectAccessible, gate, json, mockSession } from "./helpers"

const LIST = /\/api\/conversations$/
const DETAIL = /\/api\/conversations\/[^/]+$/
const SEND = /\/api\/conversations\/[^/]+\/messages$/
const RETRY = /\/api\/conversations\/[^/]+\/retry$/
const HANDOFF = /\/api\/conversations\/[^/]+\/handoff$/
const FEEDBACK = /\/api\/messages\/[^/]+\/feedback$/

const NOW = "2026-12-27T10:00:00Z"

function conversation(overrides: Record<string, unknown> = {}) {
  return {
    id: "c-1",
    title: null,
    status: "open",
    handoff_requested_at: null,
    ticket_open: false,
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  }
}

function message(overrides: Record<string, unknown> = {}) {
  return {
    id: "m-1",
    sender: "customer",
    content: "Can I return innerwear?",
    status: "complete",
    evidence: null,
    language: "en",
    sources: [],
    rating: null,
    created_at: NOW,
    ...overrides,
  }
}

const SOURCES = [
  {
    number: 1,
    document_id: "d-1",
    chunk_id: "k-1",
    title: "Return and exchange policy",
    heading: "Return and exchange policy > Items that can't be returned",
    page: null,
    excerpt: "Innerwear and swimwear can't be returned, for hygiene reasons.",
    cited: true,
  },
  {
    number: 2,
    document_id: "d-1",
    chunk_id: "k-2",
    title: "Return and exchange policy",
    heading: "Return and exchange policy > Return window",
    page: 2,
    excerpt: "You can return most items within 14 days of delivery.",
    cited: true,
  },
]

const QUESTION = message({ id: "q-1" })
const ANSWER = message({
  id: "a-1",
  sender: "assistant",
  content:
    "Innerwear can't be returned [1]. Other items can be returned within 14 days [2].",
  evidence: "strong",
  sources: SOURCES,
})
const WEAK_ANSWER = message({
  id: "a-weak",
  sender: "assistant",
  content:
    "I couldn't find this in our help articles, so I'd rather not guess. Would you like to talk to a person from our support team?",
  evidence: "weak",
})

function sse(events: [string, unknown][]) {
  return events
    .map(
      ([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
    )
    .join("")
}

function streamBody(question: unknown, reply: { content: string }) {
  const words = reply.content.split(/(?<= )/)
  return sse([
    ["start", { conversation_id: "c-1", user_message: question }],
    ["sources", { evidence: "strong", sources: SOURCES }],
    ...words.map((text): [string, unknown] => ["token", { text }]),
    ["done", { message: reply }],
  ])
}

function fulfillStream(route: Route, body: string) {
  return route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    headers: { "Cache-Control": "no-cache" },
    body,
  })
}

/** Mocks the thread endpoints. `state.thread` is served by GET and can be changed. */
async function mockThread(
  page: Page,
  thread: Record<string, unknown> = { ...conversation(), messages: [] }
) {
  const state = {
    thread,
    sent: [] as { body: unknown; auth: string | null; accept: string | null }[],
    feedback: [] as { method: string; body: unknown }[],
  }
  await mockSession(page, "customer")
  await page.route(DETAIL, (route) => json(route, 200, state.thread))
  await page.route(FEEDBACK, (route) => {
    const request = route.request()
    state.feedback.push({
      method: request.method(),
      body: request.postDataJSON(),
    })
    return request.method() === "DELETE"
      ? route.fulfill({ status: 204 })
      : json(route, 200, {
          message_id: "a-1",
          rating: request.postDataJSON().rating,
        })
  })
  return state
}

async function recordSend(
  route: Route,
  state: Awaited<ReturnType<typeof mockThread>>
) {
  const request = route.request()
  state.sent.push({
    body: request.postDataJSON(),
    auth: await request.headerValue("authorization"),
    accept: await request.headerValue("accept"),
  })
}

function messageBox(page: Page) {
  return page.getByRole("textbox", { name: "Your message" })
}

test.describe("support conversations", () => {
  test("customers reach support from the navigation and see their chats", async ({
    page,
  }) => {
    await mockSession(page, "customer")
    await page.route(LIST, (route) =>
      json(route, 200, [
        conversation({ id: "c-2", title: "refund kab tak milega?" }),
        conversation({
          id: "c-1",
          title: "Can I return innerwear?",
          status: "handoff_requested",
          handoff_requested_at: NOW,
        }),
      ])
    )
    await page.goto("/account")
    await page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "Support" })
      .click()
    await expect(page).toHaveURL(/\/support$/)
    const rows = page.getByRole("main").getByRole("listitem")
    await expect(rows).toHaveCount(2)
    await expect(rows.first()).toContainText("refund kab tak milega?")
    await expect(rows.nth(1)).toContainText("Person requested")
    await expect(rows.first().getByRole("link")).toHaveAttribute(
      "href",
      "/support/c-2"
    )
  })

  test("starts a new chat", async ({ page }) => {
    await mockThread(page)
    await page.route(LIST, (route) =>
      route.request().method() === "POST"
        ? json(route, 201, conversation())
        : json(route, 200, [])
    )
    await page.goto("/support")
    await expect(page.getByText("No conversations yet")).toBeVisible()
    await expectAccessible(page)
    await page.getByRole("button", { name: "New chat" }).click()
    await expect(page).toHaveURL(/\/support\/c-1$/)
    await expect(page.getByText("How can we help?")).toBeVisible()
  })

  test("shows loading, then an error with retry", async ({ page }) => {
    await mockSession(page, "customer")
    const pending = gate()
    let fail = true
    await page.route(LIST, async (route) => {
      await pending.promise
      return fail
        ? json(route, 500, { detail: "Internal server error" })
        : json(route, 200, [conversation({ title: "Hello" })])
    })
    await page.goto("/support")
    await expect(page.getByText("Loading your conversations…")).toBeVisible()
    pending.release()
    const alert = page.getByRole("main").getByRole("alert")
    await expect(alert).toContainText("Couldn't load your conversations")
    await expectAccessible(page)
    fail = false
    await alert.getByRole("button", { name: "Try again" }).click()
    await expect(page.getByRole("link", { name: /Hello/ })).toBeVisible()
  })

  for (const role of ["agent", "admin"] as const) {
    test(`${role} is refused on Support`, async ({ page }) => {
      await mockSession(page, role)
      await page.goto("/support/c-1")
      await expect(
        page.getByRole("heading", {
          name: "You don't have access to this page",
        })
      ).toBeVisible()
    })
  }

  test("another customer's conversation shows not found", async ({ page }) => {
    await mockSession(page, "customer")
    await page.route(DETAIL, (route) =>
      json(route, 404, { detail: "Conversation not found" })
    )
    await page.goto("/support/c-someone-else")
    await expect(
      page.getByRole("heading", { name: "Conversation not found" })
    ).toBeVisible()
    await expect(
      page.getByRole("link", { name: "Back to support" })
    ).toHaveAttribute("href", "/support")
  })
})

test.describe("chat thread", () => {
  test("streams a reply with clickable sources", async ({ page }) => {
    const state = await mockThread(page)
    await page.route(SEND, async (route) => {
      await recordSend(route, state)
      state.thread = {
        ...conversation({ title: QUESTION.content }),
        messages: [QUESTION, ANSWER],
      }
      return fulfillStream(route, streamBody(QUESTION, ANSWER))
    })

    await page.goto("/support/c-1")
    await messageBox(page).fill("  Can I return innerwear?  ")
    await messageBox(page).press("Enter")

    const reply = page.getByTestId("assistant-message")
    await expect(reply).toHaveAttribute("data-status", "complete")
    await expect(reply).toContainText("Innerwear can't be returned")
    await expect(page.getByTestId("customer-message")).toHaveText(
      /Can I return innerwear\?/
    )
    await expect(messageBox(page)).toHaveValue("")
    expect(state.sent).toEqual([
      {
        body: { content: "Can I return innerwear?" },
        auth: "Bearer access-customer",
        accept: "text/event-stream",
      },
    ])

    // [2] opens the sources and moves focus to source 2.
    const sources = reply.getByRole("list", { name: "Sources" })
    await expect(sources).toBeHidden()
    await reply
      .getByRole("button", {
        name: "Source 2: Return and exchange policy › Return window",
      })
      .click()
    await expect(sources).toBeVisible()
    const second = sources.getByTestId("source").nth(1)
    await expect(second).toBeFocused()
    await expect(second).toContainText(
      "[2] Return and exchange policy › Return window"
    )
    await expect(second).toContainText("page 2")
    await expect(second).toContainText("within 14 days of delivery")
    await expect(
      reply.getByRole("button", { name: "2 sources" })
    ).toHaveAttribute("aria-expanded", "true")
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
      "Can I return innerwear?"
    )
    await expectAccessible(page)
  })

  test("thumbs up and down save, toggle and clear", async ({ page }) => {
    const state = await mockThread(page, {
      ...conversation({ title: "Can I return innerwear?" }),
      messages: [QUESTION, ANSWER],
    })
    await page.goto("/support/c-1")
    const up = page.getByRole("button", { name: "Helpful", exact: true })
    const down = page.getByRole("button", { name: "Not helpful", exact: true })
    await expect(up).toHaveAttribute("aria-pressed", "false")

    await up.click()
    await expect(up).toHaveAttribute("aria-pressed", "true")
    await down.click()
    await expect(down).toHaveAttribute("aria-pressed", "true")
    await expect(up).toHaveAttribute("aria-pressed", "false")
    await down.click()
    await expect(down).toHaveAttribute("aria-pressed", "false")
    await expect
      .poll(() => state.feedback)
      .toEqual([
        { method: "PUT", body: { rating: "up" } },
        { method: "PUT", body: { rating: "down" } },
        { method: "DELETE", body: null },
      ])
  })

  test("a failed feedback save is undone and explained", async ({ page }) => {
    await mockThread(page, {
      ...conversation(),
      messages: [QUESTION, ANSWER],
    })
    await page.route(FEEDBACK, (route) =>
      json(route, 500, { detail: "Internal server error" })
    )
    await page.goto("/support/c-1")
    const up = page.getByRole("button", { name: "Helpful", exact: true })
    await up.click()
    await expect(page.getByRole("main").getByRole("alert")).toContainText(
      "Internal server error"
    )
    await expect(up).toHaveAttribute("aria-pressed", "false")
  })

  test("weak evidence offers a person", async ({ page }) => {
    const state = await mockThread(page, {
      ...conversation({ title: "Do you sell laptops?" }),
      messages: [message({ content: "Do you sell laptops?" }), WEAK_ANSWER],
    })
    let handoffs = 0
    await page.route(HANDOFF, (route) => {
      handoffs += 1
      return json(
        route,
        200,
        conversation({
          title: "Do you sell laptops?",
          status: "handoff_requested",
          handoff_requested_at: NOW,
        })
      )
    })
    await page.goto("/support/c-1")
    const reply = page.getByTestId("assistant-message")
    await expect(reply).toContainText("I couldn't find this")
    // Nothing to rate or cite in a fixed reply.
    await expect(reply.getByRole("button", { name: /sources?$/ })).toHaveCount(
      0
    )
    await reply.getByRole("button", { name: "Talk to a person" }).click()
    await expect(
      page.getByRole("status").filter({ hasText: "You asked for a person" })
    ).toBeVisible()
    await expect(page.getByText("Person requested")).toBeVisible()
    await expectAccessible(page)
    await expect(
      reply.getByRole("button", { name: "Talk to a person" })
    ).toHaveCount(0)
    expect(handoffs).toBe(1)
    expect(state.sent).toEqual([])
  })

  test("a reply the server replaced offers a person and shows only the saved text", async ({
    page,
  }) => {
    const question = message({
      id: "q-skip",
      content: "Can you check DRP-10001 for me?",
    })
    const replaced = message({
      id: "a-needs-person",
      sender: "assistant",
      content:
        "I can't send requests to the team or approve, refund or schedule anything myself. A support agent decides every return, exchange and refund. If you'd like, press Talk to a person and our team will take a look.",
      evidence: "needs_person",
    })
    const state = await mockThread(page)
    await page.route(SEND, async (route) => {
      await recordSend(route, state)
      state.thread = {
        ...conversation({ title: question.content }),
        messages: [question, replaced],
      }
      // The server streamed one sentence, held back the next, then saved its own reply.
      return fulfillStream(
        route,
        sse([
          ["start", { conversation_id: "c-1", user_message: question }],
          ["token", { text: "Order DRP-10001 was delivered. " }],
          ["done", { message: replaced }],
        ])
      )
    })
    let handoffs = 0
    await page.route(HANDOFF, (route) => {
      handoffs += 1
      return json(
        route,
        200,
        conversation({
          title: question.content,
          status: "handoff_requested",
          handoff_requested_at: NOW,
        })
      )
    })
    await page.goto("/support/c-1")
    await messageBox(page).fill(question.content)
    await messageBox(page).press("Enter")
    const reply = page.getByTestId("assistant-message")
    await expect(reply).toContainText("A support agent decides every return")
    await expect(reply).not.toContainText("was delivered")
    // Nothing was passed to the team, so there is no team notice yet.
    await expect(page.getByTestId("team-notice")).toHaveCount(0)
    await reply.getByRole("button", { name: "Talk to a person" }).click()
    await expect(page.getByTestId("team-notice")).toContainText(
      "You asked for a person"
    )
    expect(handoffs).toBe(1)
  })

  test("a failed reply can be retried", async ({ page }) => {
    const state = await mockThread(page)
    const failed = message({
      id: "a-failed",
      sender: "assistant",
      content: "",
      status: "failed",
    })
    await page.route(SEND, (route) => {
      state.thread = { ...conversation(), messages: [QUESTION, failed] }
      return fulfillStream(
        route,
        sse([
          ["start", { conversation_id: "c-1", user_message: QUESTION }],
          [
            "error",
            {
              detail: "Sorry, I couldn't finish that reply. Please try again.",
              message: failed,
            },
          ],
        ])
      )
    })
    let retries = 0
    const held = gate()
    await page.route(RETRY, async (route) => {
      retries += 1
      await held.promise
      state.thread = { ...conversation(), messages: [QUESTION, ANSWER] }
      return fulfillStream(route, streamBody(QUESTION, ANSWER))
    })

    await page.goto("/support/c-1")
    await messageBox(page).fill("Can I return innerwear?")
    await page.getByRole("button", { name: "Send" }).click()
    await expect(page.getByRole("main").getByRole("alert")).toContainText(
      "couldn't finish that reply"
    )
    const reply = page.getByTestId("assistant-message")
    await expect(reply).toContainText("This reply didn't finish.")
    await reply.getByRole("button", { name: "Retry" }).click()
    // The reply being replaced is hidden while the new one is on its way.
    await expect(reply).toHaveCount(1)
    await expect(reply).toHaveAttribute("data-status", "streaming")
    await expect(page.getByText("This reply didn't finish.")).toHaveCount(0)
    held.release()

    await expect(reply).toHaveAttribute("data-status", "complete")
    await expect(reply).toContainText("Innerwear can't be returned")
    await expect(page.getByTestId("customer-message")).toHaveCount(1)
    await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0)
    expect(retries).toBe(1)
  })

  test("a refused message keeps the draft and explains why", async ({
    page,
  }) => {
    await mockThread(page)
    await page.route(SEND, (route) =>
      json(route, 409, {
        detail: "A reply is still being written. Wait for it to finish.",
      })
    )
    await page.goto("/support/c-1")
    await messageBox(page).fill("Is shipping free?")
    await messageBox(page).press("Enter")
    await expect(page.getByRole("main").getByRole("alert")).toContainText(
      "still being written"
    )
    await expect(messageBox(page)).toHaveValue("Is shipping free?")
    await expect(page.getByTestId("customer-message")).toHaveCount(0)
  })

  test("control characters in pasted text are removed before sending", async ({
    page,
  }) => {
    const state = await mockThread(page)
    await page.route(SEND, async (route) => {
      await recordSend(route, state)
      return json(route, 429, { detail: "Too many messages." })
    })
    await page.goto("/support/c-1")
    await messageBox(page).fill("Is shipping\u0000 free?\u001b ")
    await messageBox(page).press("Enter")
    await expect(page.getByRole("main").getByRole("alert")).toBeVisible()
    expect(state.sent.map((sent) => sent.body)).toEqual([
      { content: "Is shipping free?" },
    ])
  })

  test("Stop ends the reply, keeps the partial text and allows a retry", async ({
    page,
  }) => {
    const state = await mockThread(page)
    // A stream that stays open until the browser aborts it, like a slow model.
    await page.addInitScript(
      ({ question, sources }) => {
        const original = window.fetch
        window.fetch = async (input, init) => {
          const url = typeof input === "string" ? input : (input as Request).url
          if (!/\/api\/conversations\/[^/]+\/messages$/.test(url)) {
            return original(input, init)
          }
          const encoder = new TextEncoder()
          const body = new ReadableStream<Uint8Array>({
            start(controller) {
              const send = (event: string, data: unknown) =>
                controller.enqueue(
                  encoder.encode(
                    `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
                  )
                )
              send("start", { conversation_id: "c-1", user_message: question })
              send("sources", { evidence: "strong", sources })
              send("token", { text: "Innerwear can't " })
              init?.signal?.addEventListener("abort", () => {
                ;(window as unknown as { __aborted: boolean }).__aborted = true
                controller.error(new DOMException("Aborted", "AbortError"))
              })
            },
          })
          return new Response(body, {
            headers: { "Content-Type": "text/event-stream" },
          })
        }
      },
      { question: QUESTION, sources: SOURCES }
    )
    await page.route(RETRY, (route) => {
      state.thread = { ...conversation(), messages: [QUESTION, ANSWER] }
      return fulfillStream(route, streamBody(QUESTION, ANSWER))
    })

    await page.goto("/support/c-1")
    await messageBox(page).fill("Can I return innerwear?")
    await messageBox(page).press("Enter")
    const reply = page.getByTestId("assistant-message")
    await expect(reply).toHaveAttribute("data-status", "streaming")
    await expect(reply).toContainText("Innerwear can't")
    await expect(messageBox(page)).toBeFocused()

    // The server saves what was written as a stopped reply.
    state.thread = {
      ...conversation(),
      messages: [
        QUESTION,
        message({
          id: "a-stopped",
          sender: "assistant",
          content: "Innerwear can't",
          status: "stopped",
        }),
      ],
    }
    await page.keyboard.press("Escape")
    expect(
      await page.evaluate(
        () => (window as unknown as { __aborted?: boolean }).__aborted
      )
    ).toBe(true)
    await expect(reply).toHaveAttribute("data-status", "stopped")
    await expect(reply).toContainText("Stopped")
    await expect(page.getByRole("button", { name: "Send" })).toBeVisible()

    await reply.getByRole("button", { name: "Retry" }).click()
    await expect(reply).toHaveAttribute("data-status", "complete")
    await expect(reply).toContainText("Other items can be returned")
  })

  test("the Stop button stops a reply that hasn't started", async ({
    page,
  }) => {
    await mockThread(page)
    const held = gate()
    await page.route(SEND, async (route) => {
      await held.promise
      return route.abort().catch(() => {})
    })
    await page.goto("/support/c-1")
    await messageBox(page).fill("Is shipping free?")
    await messageBox(page).press("Enter")
    await expect(page.getByText("Checking our policies…")).toBeVisible()
    await page.getByRole("button", { name: "Stop reply" }).click()
    await expect(page.getByText("Checking our policies…")).toHaveCount(0)
    await expect(page.getByRole("button", { name: "Send" })).toBeVisible()
    held.release()
  })

  test("starter questions fill the box, in English, Hinglish and Hindi", async ({
    page,
  }) => {
    await mockThread(page)
    await page.goto("/support/c-1")
    const starters = page.getByRole("list", { name: "Suggested questions" })
    await expect(starters.getByRole("button")).toHaveCount(4)
    await starters
      .getByRole("button", { name: "refund kab tak milega?" })
      .click()
    await expect(messageBox(page)).toHaveValue("refund kab tak milega?")
    await expect(messageBox(page)).toBeFocused()
  })

  test("Shift+Enter adds a line and long messages are refused", async ({
    page,
  }) => {
    await mockThread(page)
    await page.goto("/support/c-1")
    await messageBox(page).fill("line one")
    await messageBox(page).press("Shift+Enter")
    await messageBox(page).pressSequentially("line two")
    await expect(messageBox(page)).toHaveValue("line one\nline two")
    await messageBox(page).fill("x".repeat(2001))
    await expect(page.getByText("2001/2000")).toBeVisible()
    await expect(page.getByRole("button", { name: "Send" })).toBeDisabled()
  })

  test("older replies with 【n】 citations and bold show clean, clickable sources", async ({
    page,
  }) => {
    const legacy = {
      ...ANSWER,
      content:
        "**Innerwear** can't be returned【1】. Other items can be returned within **14 days**【 2 】.",
    }
    const state = await mockThread(page)
    await page.route(SEND, async (route) => {
      state.thread = { ...conversation(), messages: [QUESTION, legacy] }
      return fulfillStream(
        route,
        sse([
          ["start", { conversation_id: "c-1", user_message: QUESTION }],
          ["sources", { evidence: "strong", sources: SOURCES }],
          ["token", { text: "**Innerwear** can't be returned【" }],
          ["token", { text: "1】. Other items can be returned within **14 " }],
          ["token", { text: "days*" }],
          ["token", { text: "*【 2 】." }],
          ["done", { message: legacy }],
        ])
      )
    })
    await page.goto("/support/c-1")
    await messageBox(page).fill(QUESTION.content)
    await messageBox(page).press("Enter")

    const reply = page.getByTestId("assistant-message")
    await expect(reply).toHaveAttribute("data-status", "complete")
    await expect(reply).toContainText("Innerwear can't be returned")
    await expect(reply).toContainText("within 14 days")
    await expect(reply).not.toContainText("*")
    await expect(reply).not.toContainText("【")
    await reply
      .getByRole("button", {
        name: "Source 2: Return and exchange policy › Return window",
      })
      .click()
    await expect(
      reply.getByRole("list", { name: "Sources" }).getByTestId("source").nth(1)
    ).toBeFocused()
    await expect(
      reply.getByRole("button", { name: /^Source 1:/ })
    ).toBeVisible()
  })

  test("replies are plain text, never HTML", async ({ page }) => {
    await mockThread(page, {
      ...conversation(),
      messages: [
        QUESTION,
        message({
          id: "a-html",
          sender: "assistant",
          content: '<img src=x onerror="window.__xss=1"> [7] not a source',
        }),
      ],
    })
    await page.goto("/support/c-1")
    const reply = page.getByTestId("assistant-message")
    await expect(reply).toContainText('<img src=x onerror="window.__xss=1">')
    await expect(reply).toContainText("[7] not a source")
    await expect(reply.locator("img")).toHaveCount(0)
    expect(
      await page.evaluate(() => (window as unknown as { __xss?: number }).__xss)
    ).toBeUndefined()
  })
})

for (const path of ["/support", "/support/c-1"]) {
  test(`${path} fits a phone and passes accessibility checks`, async ({
    page,
  }) => {
    await mockThread(page, {
      ...conversation({ title: "A very long title ".repeat(8) }),
      messages: [
        QUESTION,
        ANSWER,
        message({ id: "q-2", content: "x".repeat(300) }),
      ],
    })
    await page.route(LIST, (route) =>
      json(route, 200, [
        conversation({ title: "A very long title ".repeat(8) }),
      ])
    )
    await page.goto(path)
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible()
    const overflow = await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth
    )
    expect(overflow).toBeLessThanOrEqual(0)
    await expectAccessible(page)
  })
}

test.describe("replies from the support team", () => {
  const AGENT_REPLY = message({
    id: "ag-1",
    sender: "agent",
    content: "Hi, I've checked with the warehouse. Your refund was sent today.",
    language: "en",
  })

  test("an agent's reply appears by polling and is announced", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date(NOW) })
    const state = await mockThread(page, {
      ...conversation({
        title: "Do you sell laptops?",
        status: "handoff_requested",
        handoff_requested_at: NOW,
        ticket_open: true,
      }),
      messages: [message({ content: "Do you sell laptops?" }), WEAK_ANSWER],
    })
    await page.goto("/support/c-1")
    await expect(page.getByTestId("team-notice")).toContainText(
      "You asked for a person"
    )
    await expect(page.getByTestId("agent-message")).toHaveCount(0)

    state.thread = {
      ...state.thread,
      messages: [
        message({ content: "Do you sell laptops?" }),
        WEAK_ANSWER,
        AGENT_REPLY,
      ],
    }
    await page.clock.fastForward(6000)
    const reply = page.getByTestId("agent-message")
    await expect(reply).toContainText("Your refund was sent today.")
    await expect(reply).toContainText("Support team")
    // The agent's identity isn't shown, and there's nothing to rate or retry.
    await expect(reply).not.toContainText("@")
    await expect(reply.getByRole("button")).toHaveCount(0)
    await expect(page.getByRole("button", { name: "Get a reply" })).toHaveCount(
      0
    )
    await expect(
      page.getByText("Support team replied: Hi, I've checked")
    ).toBeAttached()
    expect(state.sent).toEqual([])
  })

  test("chats without an open ticket are not polled", async ({ page }) => {
    await page.clock.install({ time: new Date(NOW) })
    await mockThread(page, {
      ...conversation({ title: "Can I return innerwear?" }),
      messages: [QUESTION, ANSWER],
    })
    let loads = 0
    await page.route(DETAIL, (route) => {
      loads += 1
      return route.fallback()
    })
    await page.goto("/support/c-1")
    await expect(page.getByTestId("assistant-message")).toBeVisible()
    await page.clock.fastForward(20_000)
    await expect(page.getByTestId("assistant-message")).toBeVisible()
    expect(loads).toBe(1)
  })

  test("a reply that passes the chat to the team shows it, and the customer can still ask", async ({
    page,
  }) => {
    const question = message({
      id: "q-laptop",
      content: "Do you sell laptops?",
    })
    const state = await mockThread(page)
    await page.route(SEND, async (route) => {
      await recordSend(route, state)
      state.thread = {
        ...conversation({ title: question.content, ticket_open: true }),
        messages: [question, WEAK_ANSWER],
      }
      return fulfillStream(
        route,
        sse([
          ["start", { conversation_id: "c-1", user_message: question }],
          ["sources", { evidence: "weak", sources: [] }],
          ["token", { text: WEAK_ANSWER.content }],
          ["done", { message: WEAK_ANSWER }],
        ])
      )
    })
    await page.route(HANDOFF, (route) =>
      json(
        route,
        200,
        conversation({
          title: question.content,
          status: "handoff_requested",
          handoff_requested_at: NOW,
          ticket_open: true,
        })
      )
    )
    await page.goto("/support/c-1")
    await messageBox(page).fill(question.content)
    await messageBox(page).press("Enter")
    await expect(page.getByTestId("team-notice")).toContainText(
      "Our support team has been told about this conversation"
    )
    await page.getByRole("button", { name: "Talk to a person" }).click()
    await expect(page.getByTestId("team-notice")).toContainText(
      "You asked for a person"
    )
    await expect(
      page.getByRole("button", { name: "Talk to a person" })
    ).toHaveCount(0)
  })
})
