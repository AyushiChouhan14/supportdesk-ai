import { expect, test, type Page, type Request } from "@playwright/test"

import { expectAccessible, json, mockSession } from "./helpers"

const LIST = /\/api\/tickets\?/
const ASSIGNEES = /\/api\/tickets\/assignees$/
const DETAIL = /\/api\/tickets\/tk-1$/
const REPLY = /\/api\/tickets\/tk-1\/reply$/
const SUGGEST = /\/api\/tickets\/tk-1\/suggestion$/

const NOW = "2026-12-27T10:00:00Z"
const ME = { id: "u-agent", email: "agent@drapeo.demo", role: "agent" }
const PRIYA = { id: "u-priya", email: "priya@drapeo.demo", role: "agent" }
const SUGGESTION =
  "Hi, thanks for your patience. I'm checking your refund with our team now."

function summary(overrides: Record<string, unknown> = {}) {
  return {
    id: "tk-1",
    conversation_id: "c-1",
    conversation_title: "refund kab milega?",
    customer_email: "asha@example.com",
    status: "open",
    priority: "high",
    category: "refund",
    reason: "customer_request",
    assignee: null,
    preview: "refund kab milega? 5 din ho gaye",
    suggestion_status: "ready",
    version: 1,
    created_at: NOW,
    updated_at: NOW,
    replied_at: null,
    resolved_at: null,
    ...overrides,
  }
}

function chatMessage(overrides: Record<string, unknown> = {}) {
  return {
    id: "m-1",
    sender: "customer",
    content: "refund kab milega? 5 din ho gaye",
    status: "complete",
    evidence: null,
    language: "hinglish",
    sources: [],
    rating: null,
    created_at: NOW,
    author_email: null,
    ...overrides,
  }
}

function detail(overrides: Record<string, unknown> = {}) {
  return {
    ...summary(),
    suggested_reply: SUGGESTION,
    handoff_requested: true,
    resolved_by: null,
    messages: [
      chatMessage(),
      chatMessage({
        id: "m-2",
        sender: "assistant",
        content: "I couldn't find this. Would you like to talk to a person?",
        evidence: "weak",
      }),
    ],
    ...overrides,
  }
}

function page(items: unknown[], total = items.length, offset = 0) {
  return { items, total, limit: 20, offset }
}

/** Serves the ticket list and records every query it was asked for. */
async function mockInbox(
  page_: Page,
  respond: (url: URL) => unknown = () => page([summary()])
) {
  const queries: URLSearchParams[] = []
  await mockSession(page_, "agent")
  await page_.route(LIST, (route) => {
    const url = new URL(route.request().url())
    queries.push(url.searchParams)
    return json(route, 200, respond(url))
  })
  return queries
}

/** Serves one ticket. `state.ticket` is what GET returns; writes are recorded. */
function ticketState(initial: Record<string, unknown> = detail()) {
  const state = {
    ticket: initial,
    writes: [] as { method: string; url: string; body: unknown }[],
  }
  return state
}

async function routeTicket(
  page_: Page,
  state: ReturnType<typeof ticketState>,
  handlers: {
    patch?: (body: Record<string, unknown>) => [number, unknown]
    reply?: (body: Record<string, unknown>) => [number, unknown]
    suggest?: () => [number, unknown]
  } = {}
) {
  await mockSession(page_, "agent")
  const record = (request: Request) => {
    const body = request.postDataJSON() as Record<string, unknown> | null
    state.writes.push({
      method: request.method(),
      url: request.url(),
      body,
    })
    return body ?? {}
  }
  await page_.route(ASSIGNEES, (route) => json(route, 200, [ME, PRIYA]))
  await page_.route(DETAIL, (route) => {
    const request = route.request()
    if (request.method() === "GET") return json(route, 200, state.ticket)
    const [status, body] = handlers.patch?.(record(request)) ?? [500, {}]
    return json(route, status, body)
  })
  await page_.route(REPLY, (route) => {
    const [status, body] = handlers.reply?.(record(route.request())) ?? [
      500,
      {},
    ]
    return json(route, status, body)
  })
  await page_.route(SUGGEST, (route) => {
    record(route.request())
    const [status, body] = handlers.suggest?.() ?? [500, {}]
    return json(route, status, body)
  })
}

function replyBox(page_: Page) {
  return page_.getByRole("textbox", { name: "Reply to the customer" })
}

test.describe("ticket queue", () => {
  test("lists tickets and links each one", async ({ page: p }) => {
    const queries = await mockInbox(p, () =>
      page([
        summary(),
        summary({
          id: "tk-2",
          priority: "low",
          category: "other",
          reason: "weak_evidence",
          conversation_title: null,
          assignee: ME,
          suggestion_status: "pending",
        }),
      ])
    )
    await p.goto("/agent")
    const rows = p.getByTestId("ticket-row")
    await expect(rows).toHaveCount(2)
    await expect(rows.first()).toContainText("refund kab milega?")
    await expect(rows.first()).toContainText("High")
    await expect(rows.first()).toContainText("Asked for a person")
    await expect(rows.first()).toContainText("Unassigned")
    await expect(rows.first()).toContainText("Suggestion ready")
    await expect(rows.nth(1)).toContainText("Untitled conversation")
    await expect(rows.nth(1)).toContainText("Assistant wasn't sure")
    await expect(rows.nth(1)).toContainText("You")
    await expect(rows.first()).toHaveAttribute("href", "/agent/tickets/tk-1")
    await expect(p.getByText("Showing 1–2 of 2 open tickets")).toBeVisible()
    expect(Object.fromEntries(queries[0])).toEqual({
      status: "open",
      assignee: "any",
      limit: "20",
      offset: "0",
    })
  })

  test("filters live in the URL and are sent to the server", async ({
    page: p,
  }) => {
    const queries = await mockInbox(p, (url) =>
      url.searchParams.get("category") === "delivery"
        ? page([])
        : page([summary()])
    )
    await p.goto("/agent")
    await expect(p.getByTestId("ticket-row")).toHaveCount(1)

    await p.getByLabel("Priority").selectOption("urgent")
    await expect(p).toHaveURL(/\/agent\?priority=urgent$/)
    await p.getByLabel("Assigned").selectOption("me")
    await expect(p).toHaveURL(/priority=urgent&assignee=me$/)
    await p.getByLabel("Category").selectOption("delivery")
    await expect(p.getByText("No tickets match these filters")).toBeVisible()
    await expectAccessible(p)
    const last = Object.fromEntries(queries.at(-1) ?? [])
    expect(last).toMatchObject({
      priority: "urgent",
      category: "delivery",
      assignee: "me",
      status: "open",
    })

    await p.getByRole("link", { name: "Clear filters" }).click()
    await expect(p).toHaveURL(/\/agent$/)
    await expect(p.getByTestId("ticket-row")).toHaveCount(1)

    // Unknown values in the URL fall back to the defaults.
    await p.goto("/agent?status=deleted&priority=meh&page=-4")
    await expect(p.getByTestId("ticket-row")).toHaveCount(1)
    expect(Object.fromEntries(queries.at(-1) ?? [])).toEqual({
      status: "open",
      assignee: "any",
      limit: "20",
      offset: "0",
    })
  })

  test("resolved tickets show when they were resolved", async ({ page: p }) => {
    await mockInbox(p, (url) =>
      url.searchParams.get("status") === "resolved"
        ? page([
            summary({
              status: "resolved",
              resolved_at: NOW,
              replied_at: NOW,
            }),
          ])
        : page([])
    )
    await p.goto("/agent")
    await expect(p.getByText("No open tickets")).toBeVisible()
    await p.getByLabel("Status").selectOption("resolved")
    await expect(p).toHaveURL(/status=resolved/)
    await expect(p.getByTestId("ticket-row")).toContainText("Resolved")
    await expect(p.getByText("Showing 1–1 of 1 resolved ticket")).toBeVisible()
  })

  test("pages through tickets", async ({ page: p }) => {
    const queries = await mockInbox(p, (url) => {
      const offset = Number(url.searchParams.get("offset"))
      const count = Math.max(0, Math.min(20, 25 - offset))
      return page(
        Array.from({ length: count }, (_, i) =>
          summary({
            id: `tk-${offset + i}`,
            conversation_title: `Ticket ${offset + i + 1}`,
          })
        ),
        25,
        offset
      )
    })
    await p.goto("/agent")
    const nav = p.getByRole("navigation", { name: "Ticket pages" })
    await expect(nav).toContainText("Page 1 of 2")
    await nav.getByRole("link", { name: "Next" }).click()
    await expect(p).toHaveURL(/\/agent\?page=2$/)
    await expect(p.getByText("Showing 21–25 of 25 open tickets")).toBeVisible()
    await expect(p.getByTestId("ticket-row")).toHaveCount(5)
    expect(queries.at(-1)?.get("offset")).toBe("20")
    await nav.getByRole("link", { name: "Previous" }).click()
    await expect(p).toHaveURL(/\/agent$/)

    await p.goto("/agent?page=9")
    await expect(p.getByText("Nothing on this page")).toBeVisible()
    await p.getByRole("link", { name: "Go to the first page" }).click()
    await expect(p.getByTestId("ticket-row")).toHaveCount(20)
  })

  test("shows loading, then an error with retry", async ({ page: p }) => {
    let fail = true
    await mockSession(p, "agent")
    await p.route(LIST, async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 300))
      return fail
        ? json(route, 500, { detail: "Server error" })
        : json(route, 200, page([summary()]))
    })
    await p.goto("/agent")
    await expect(p.getByText("Loading tickets…")).toBeVisible()
    await expect(p.getByText("Couldn't load tickets")).toBeVisible()
    await expectAccessible(p)
    fail = false
    await p.getByRole("button", { name: "Try again" }).click()
    await expect(p.getByTestId("ticket-row")).toHaveCount(1)
  })
})

test.describe("ticket detail", () => {
  test("shows the conversation and prefills the suggestion without sending it", async ({
    page: p,
  }) => {
    const state = ticketState()
    await routeTicket(p, state, {
      reply: (body) => {
        state.ticket = detail({
          version: 2,
          assignee: ME,
          replied_at: NOW,
          messages: [
            ...(state.ticket.messages as unknown[]),
            chatMessage({
              id: "m-3",
              sender: "agent",
              content: String(body.content),
              author_email: ME.email,
            }),
          ],
        })
        return [200, state.ticket]
      },
    })
    await p.goto("/agent/tickets/tk-1")
    await expect(
      p.getByRole("heading", { name: "refund kab milega?" })
    ).toBeVisible()
    await expect(p.getByTestId("transcript-customer")).toContainText(
      "5 din ho gaye"
    )
    await expect(p.getByTestId("transcript-assistant")).toBeVisible()
    await expect(p.getByTestId("suggestion")).toContainText(
      "AI-suggested reply"
    )
    await expect(replyBox(p)).toHaveValue(SUGGESTION)
    await expectAccessible(p)

    // Editing and waiting never sends anything.
    await replyBox(p).fill(`${SUGGESTION} It should reach you by Friday.`)
    await p.waitForTimeout(500)
    expect(state.writes).toEqual([])

    await p.getByRole("button", { name: "Send reply" }).click()
    await expect(p.getByTestId("transcript-agent")).toContainText(
      "It should reach you by Friday."
    )
    await expect(p.getByTestId("transcript-agent")).toContainText(ME.email)
    await expect(replyBox(p)).toHaveValue("")
    expect(state.writes).toEqual([
      {
        method: "POST",
        url: expect.stringMatching(REPLY),
        body: {
          version: 1,
          content: `${SUGGESTION} It should reach you by Friday.`,
        },
      },
    ])
    await expect(p.getByLabel("Assigned to")).toHaveValue(ME.id)
  })

  test("assigns, changes priority and category with the version it saw", async ({
    page: p,
  }) => {
    const state = ticketState()
    await routeTicket(p, state, {
      patch: (body) => {
        const version = Number(state.ticket.version) + 1
        const change: Record<string, unknown> = { version }
        if ("assigned_to" in body)
          change.assignee = body.assigned_to === PRIYA.id ? PRIYA : ME
        if (body.priority) change.priority = body.priority
        if (body.category) change.category = body.category
        state.ticket = { ...state.ticket, ...change }
        return [200, state.ticket]
      },
    })
    await p.goto("/agent/tickets/tk-1")
    await p.getByRole("button", { name: "Assign to me" }).click()
    await expect(p.getByLabel("Assigned to")).toHaveValue(ME.id)
    await expect(p.getByRole("button", { name: "Assign to me" })).toHaveCount(0)
    await p.getByLabel("Priority").selectOption("urgent")
    await expect(p.getByText("Version 3")).toBeVisible()
    await p.getByLabel("Category").selectOption("delivery")
    await expect(p.getByText("Version 4")).toBeVisible()
    expect(state.writes.map((w) => w.body)).toEqual([
      { version: 1, assigned_to: ME.id },
      { version: 2, priority: "urgent" },
      { version: 3, category: "delivery" },
    ])
  })

  test("a conflicting change is refused, explained and reloaded", async ({
    page: p,
  }) => {
    const state = ticketState()
    await routeTicket(p, state, {
      patch: () => {
        // Another agent took the ticket first.
        state.ticket = detail({ version: 2, assignee: PRIYA })
        return [
          409,
          {
            detail:
              "Someone else changed this ticket. Review the latest version and try again.",
          },
        ]
      },
    })
    await p.goto("/agent/tickets/tk-1")
    await replyBox(p).fill("My own draft")
    await p.getByLabel("Priority").selectOption("low")
    await expect(
      p
        .getByRole("alert")
        .filter({ hasText: "Someone else changed this ticket" })
    ).toBeVisible()
    await expect(p.getByLabel("Assigned to")).toHaveValue(PRIYA.id)
    await expect(p.getByLabel("Priority")).toHaveValue("high")
    await expect(p.getByText("Version 2")).toBeVisible()
    await expect(replyBox(p)).toHaveValue("My own draft")
    await expect(p.getByRole("button", { name: "Send reply" })).toBeDisabled()
    await expect(
      p.getByText(`Assigned to ${PRIYA.email}. Assign it to yourself to reply.`)
    ).toBeVisible()
  })

  test("resolving asks first and then closes the ticket", async ({
    page: p,
  }) => {
    const state = ticketState(detail({ assignee: ME }))
    await routeTicket(p, state, {
      patch: () => {
        state.ticket = {
          ...state.ticket,
          version: 2,
          status: "resolved",
          resolved_at: NOW,
          resolved_by: ME,
        }
        return [200, state.ticket]
      },
    })
    await p.goto("/agent/tickets/tk-1")
    await p.getByRole("button", { name: "Resolve", exact: true }).click()
    await expect(p.getByRole("button", { name: "Cancel" })).toBeFocused()
    await p.getByRole("button", { name: "Cancel" }).click()
    expect(state.writes).toEqual([])
    await p.getByRole("button", { name: "Resolve", exact: true }).click()
    await p.getByRole("button", { name: "Resolve ticket" }).click()
    await expect(p.getByText(`Resolved by ${ME.email}`)).toBeVisible()
    await expect(replyBox(p)).toHaveCount(0)
    await expect(p.getByLabel("Priority")).toBeDisabled()
    expect(state.writes.map((w) => w.body)).toEqual([
      { version: 1, status: "resolved" },
    ])
  })

  test("a suggestion being drafted fills the box when it arrives", async ({
    page: p,
  }) => {
    await p.clock.install({ time: new Date(NOW) })
    const state = ticketState(
      detail({ suggestion_status: "pending", suggested_reply: null })
    )
    await routeTicket(p, state)
    await p.goto("/agent/tickets/tk-1")
    await expect(p.getByText("Drafting a suggested reply…")).toBeVisible()
    await expect(replyBox(p)).toHaveValue("")
    state.ticket = detail()
    await p.clock.fastForward(6000)
    await expect(replyBox(p)).toHaveValue(SUGGESTION)
    expect(state.writes).toEqual([])
  })

  test("a failed suggestion can be drafted again", async ({ page: p }) => {
    const state = ticketState(
      detail({ suggestion_status: "failed", suggested_reply: null })
    )
    await routeTicket(p, state, {
      suggest: () => {
        state.ticket = detail({
          suggestion_status: "pending",
          suggested_reply: null,
        })
        return [202, state.ticket]
      },
    })
    await p.goto("/agent/tickets/tk-1")
    await expect(p.getByText("Couldn't draft a suggestion")).toBeVisible()
    await p.getByRole("button", { name: "Try again" }).click()
    await expect(p.getByText("Drafting a suggested reply…")).toBeVisible()
    expect(state.writes).toHaveLength(1)
    expect(state.writes[0].url).toMatch(SUGGEST)
  })

  test("a ticket from another store shows not found", async ({ page: p }) => {
    await mockSession(p, "agent")
    await p.route(ASSIGNEES, (route) => json(route, 200, [ME]))
    await p.route(DETAIL, (route) =>
      json(route, 404, { detail: "Ticket not found" })
    )
    await p.goto("/agent/tickets/tk-1")
    await expect(p.getByText("Ticket not found")).toBeVisible()
    await p.getByRole("link", { name: "Back to the queue" }).click()
    await expect(p).toHaveURL(/\/agent$/)
  })

  test("customers are refused", async ({ page: p }) => {
    await mockSession(p, "customer")
    let asked = false
    await p.route(DETAIL, (route) => {
      asked = true
      return json(route, 403, { detail: "Forbidden" })
    })
    await p.goto("/agent/tickets/tk-1")
    await expect(
      p.getByRole("heading", { name: "You don't have access to this page" })
    ).toBeVisible()
    expect(asked).toBe(false)
  })
})

for (const path of ["/agent", "/agent/tickets/tk-1"]) {
  test(`${path} fits a phone and passes accessibility checks`, async ({
    page: p,
  }) => {
    const long = "A very long title ".repeat(8)
    await mockInbox(p, () =>
      page([summary({ conversation_title: long, preview: "x".repeat(300) })])
    )
    const state = ticketState(
      detail({
        conversation_title: long,
        messages: [chatMessage({ content: "y".repeat(400) })],
      })
    )
    await routeTicket(p, state)
    await p.goto(path)
    await expect(p.getByRole("heading", { level: 1 })).toBeVisible()
    const overflow = await p.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth
    )
    expect(overflow).toBeLessThanOrEqual(0)
    await expectAccessible(p)
  })
}
