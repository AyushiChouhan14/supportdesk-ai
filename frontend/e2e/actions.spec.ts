import { expect, test, type Page, type Request } from "@playwright/test"

import { expectAccessible, gate, json, mockSession } from "./helpers"

const THREAD = /\/api\/conversations\/c-1$/
const CONFIRM = /\/api\/actions$/
const QUEUE = /\/api\/actions\?/
const APPROVE = /\/api\/actions\/ar-1\/approve$/
const REJECT = /\/api\/actions\/ar-1\/reject$/

const NOW = "2026-12-27T10:00:00Z"

const PROPOSAL = {
  type: "return",
  order_number: "DRP-10001",
  item_number: 1,
  product_name: "Indigo Kurta",
  size: "M",
  colour: "Indigo",
  quantity: 1,
  new_size: null,
  refund_paise: 149_900,
  last_return_date: "2027-01-05",
}

function message(overrides: Record<string, unknown> = {}) {
  return {
    id: "m-1",
    sender: "customer",
    content: "I want to return item 1 of DRP-10001",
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

const OFFER = message({
  id: "a-1",
  sender: "assistant",
  content:
    "I can set up a return for item 1 (Indigo Kurta). Check the details and press Confirm to send it; a support agent will then review it.",
  evidence: "tools",
  proposal: PROPOSAL,
})

function thread(overrides: Record<string, unknown> = {}, offer = OFFER) {
  return {
    id: "c-1",
    title: "I want to return item 1 of DRP-10001",
    status: "open",
    handoff_requested_at: null,
    ticket_open: false,
    action_pending: false,
    created_at: NOW,
    updated_at: NOW,
    messages: [message(), offer],
    ...overrides,
  }
}

function created(overrides: Record<string, unknown> = {}) {
  return {
    id: "ar-1",
    type: "return",
    status: "pending",
    message_id: "a-1",
    conversation_id: "c-1",
    order_number: "DRP-10001",
    product_name: "Indigo Kurta",
    size: "M",
    colour: "Indigo",
    quantity: 1,
    new_size: null,
    refund_paise: 149_900,
    requested_at: NOW,
    decided_at: null,
    decision_note: null,
    ...overrides,
  }
}

async function mockThread(page: Page, initial = thread()) {
  const state = { thread: initial, loads: 0 }
  await mockSession(page, "customer")
  await page.route(THREAD, (route) => {
    state.loads += 1
    return json(route, 200, state.thread)
  })
  return state
}

type Sent = { key: string | null; body: unknown; auth: string | null }

async function recordConfirm(request: Request, sent: Sent[]) {
  sent.push({
    key: await request.headerValue("idempotency-key"),
    body: request.postDataJSON(),
    auth: await request.headerValue("authorization"),
  })
}

test.describe("confirming a return in chat", () => {
  test("nothing is sent until Confirm, and a double click sends one request", async ({
    page,
  }) => {
    await mockThread(page)
    const sent: Sent[] = []
    const hold = gate()
    await page.route(CONFIRM, async (route) => {
      await recordConfirm(route.request(), sent)
      await hold.promise
      return json(route, 201, created())
    })
    await page.goto("/support/c-1")

    const card = page.getByTestId("proposal-card")
    await expect(card).toContainText("Return request")
    await expect(card).toContainText("Indigo Kurta (M, Indigo)")
    await expect(card).toContainText("DRP-10001, item 1")
    await expect(card).toContainText("₹1,499")
    await expect(card).toContainText("(simulated)")
    await expect(card).toContainText("5 Jan 2027")
    await expectAccessible(page)
    expect(sent).toEqual([])

    const confirm = card.getByRole("button", { name: "Confirm return" })
    await confirm.dblclick()
    const sending = card.getByRole("button", { name: "Sending…" })
    await expect(sending).toBeDisabled()
    hold.release()

    await expect(card.getByRole("status")).toContainText("Waiting for review")
    await expect(card.getByRole("button")).toHaveCount(0)
    expect(sent).toHaveLength(1)
    expect(sent[0].body).toEqual({ message_id: "a-1" })
    expect(sent[0].auth).toBe("Bearer access-customer")
    expect(sent[0].key).toMatch(/^[A-Za-z0-9_-]{16,128}$/)
  })

  test("a retry after a dropped connection reuses the same key", async ({
    page,
  }) => {
    await mockThread(page)
    const sent: Sent[] = []
    await page.route(CONFIRM, async (route) => {
      await recordConfirm(route.request(), sent)
      return sent.length === 1
        ? route.abort("connectionreset")
        : json(route, 200, created())
    })
    await page.goto("/support/c-1")
    const card = page.getByTestId("proposal-card")
    await card.getByRole("button", { name: "Confirm return" }).click()
    await expect(card.getByRole("alert")).toContainText("Couldn't")
    await card.getByRole("button", { name: "Confirm return" }).click()
    await expect(card.getByRole("status")).toContainText("Waiting for review")
    expect(sent).toHaveLength(2)
    expect(sent[1].key).toBe(sent[0].key)
  })

  test("a refused request shows why and reloads the chat", async ({ page }) => {
    const state = await mockThread(page)
    await page.route(CONFIRM, (route) =>
      json(route, 409, {
        detail: "There is already an open request for this item",
      })
    )
    await page.goto("/support/c-1")
    await expect(page.getByTestId("proposal-card")).toBeVisible()
    const loadsBefore = state.loads
    await page
      .getByTestId("proposal-card")
      .getByRole("button", { name: "Confirm return" })
      .click()
    await expect(
      page.getByTestId("proposal-card").getByRole("alert")
    ).toContainText("There is already an open request for this item")
    await expect.poll(() => state.loads).toBeGreaterThan(loadsBefore)
  })

  test("an exchange shows the size change and no refund", async ({ page }) => {
    await mockThread(
      page,
      thread(
        {},
        message({
          ...OFFER,
          proposal: {
            ...PROPOSAL,
            type: "exchange",
            new_size: "L",
            refund_paise: null,
          },
        })
      )
    )
    await page.goto("/support/c-1")
    const card = page.getByTestId("proposal-card")
    await expect(card).toContainText("Exchange request")
    await expect(card).toContainText("M → L")
    await expect(card).not.toContainText("Refund")
    await expect(
      card.getByRole("button", { name: "Confirm exchange" })
    ).toBeVisible()
  })

  test("a pending request is polled until the team decides", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date(NOW) })
    const pendingAction = {
      id: "ar-1",
      type: "return",
      status: "pending",
      decision_note: null,
      requested_at: NOW,
      decided_at: null,
    }
    const pendingOffer = message({ ...OFFER, action: pendingAction })
    const state = await mockThread(
      page,
      thread({ action_pending: true }, pendingOffer)
    )
    await page.goto("/support/c-1")
    const card = page.getByTestId("proposal-card")
    await expect(card).toHaveAttribute("data-status", "pending")

    state.thread = {
      ...thread({ action_pending: false }),
      messages: [
        message(),
        message({
          ...pendingOffer,
          action: {
            ...pendingAction,
            status: "rejected",
            decision_note: "The tags were removed.",
            decided_at: NOW,
          },
        }),
        message({
          id: "ag-1",
          sender: "agent",
          content:
            "Your return request for Indigo Kurta (M) from order DRP-10001 wasn't approved. Reason: The tags were removed.",
        }),
      ],
    }
    await page.clock.fastForward(6000)
    await expect(card).toHaveAttribute("data-status", "rejected")
    await expect(card).toContainText("Not approved")
    await expect(card).toContainText("Reason: The tags were removed.")
    await expect(page.getByTestId("agent-message")).toContainText(
      "wasn't approved"
    )

    // Decided: no more polling.
    const loads = state.loads
    await page.clock.fastForward(20_000)
    expect(state.loads).toBe(loads)
  })
})

function summary(overrides: Record<string, unknown> = {}) {
  return {
    ...created(),
    customer_email: "asha@example.com",
    order_status: "delivered",
    delivered_at: "2026-12-22T10:00:00Z",
    last_return_date: "2027-01-05",
    within_window_when_requested: true,
    new_size_stock: null,
    decided_by: null,
    ...overrides,
  }
}

function page_(items: unknown[], total = items.length, offset = 0) {
  return { items, total, limit: 20, offset }
}

async function mockQueue(
  page: Page,
  respond: (url: URL) => unknown = () => page_([summary()])
) {
  const queries: URLSearchParams[] = []
  await mockSession(page, "agent")
  await page.route(QUEUE, (route) => {
    const url = new URL(route.request().url())
    queries.push(url.searchParams)
    return json(route, 200, respond(url))
  })
  return queries
}

test.describe("request queue", () => {
  test("lists pending requests with what the agent needs to decide", async ({
    page,
  }) => {
    const queries = await mockQueue(page, () =>
      page_([
        summary(),
        summary({
          id: "ar-2",
          type: "exchange",
          new_size: "L",
          refund_paise: null,
          new_size_stock: 0,
        }),
      ])
    )
    await page.goto("/agent/requests")
    await expect(
      page.getByRole("link", { name: "Requests", exact: true })
    ).toHaveAttribute("aria-current", "page")
    const rows = page.getByTestId("request-row")
    await expect(rows).toHaveCount(2)
    await expect(rows.first()).toContainText("Indigo Kurta (M, Indigo)")
    await expect(rows.first()).toContainText("asha@example.com")
    await expect(rows.first()).toContainText("DRP-10001")
    await expect(rows.first()).toContainText("₹1,499")
    await expect(rows.first()).toContainText("Asked in time (by 5 Jan 2027)")
    await expect(rows.nth(1)).toContainText("M → L")
    await expect(rows.nth(1)).toContainText("(0 in stock)")
    await expect(
      page.getByText("Showing 1–2 of 2 pending requests")
    ).toBeVisible()
    await expectAccessible(page)
    expect(Object.fromEntries(queries[0])).toEqual({
      status: "pending",
      limit: "20",
      offset: "0",
    })
  })

  test("filters live in the URL", async ({ page }) => {
    const queries = await mockQueue(page, (url) =>
      url.searchParams.get("status") === "approved"
        ? page_([])
        : page_([summary()])
    )
    await page.goto("/agent/requests")
    await expect(page.getByTestId("request-row")).toHaveCount(1)
    await page.getByLabel("Type").selectOption("exchange")
    await expect(page).toHaveURL(/\/agent\/requests\?type=exchange$/)
    await page.getByLabel("Status").selectOption("approved")
    await expect(page).toHaveURL(/status=approved&type=exchange$/)
    await expect(
      page.getByText("No requests match these filters")
    ).toBeVisible()
    expect(Object.fromEntries(queries.at(-1) ?? [])).toMatchObject({
      status: "approved",
      type: "exchange",
    })
  })

  test("approving sends one request and refreshes the queue", async ({
    page,
  }) => {
    let decided = false
    await mockQueue(page, () => (decided ? page_([]) : page_([summary()])))
    const hold = gate()
    const approvals: (string | null)[] = []
    await page.route(APPROVE, async (route) => {
      approvals.push(route.request().postData())
      await hold.promise
      decided = true
      return json(route, 200, {
        ...summary({ status: "approved", decided_at: NOW }),
        history: [],
      })
    })
    await page.goto("/agent/requests")
    const row = page.getByTestId("request-row")
    await row.getByRole("button", { name: "Approve" }).dblclick()
    await expect(row.getByRole("button", { name: "Approving…" })).toBeDisabled()
    hold.release()
    await expect(page.getByText("No pending requests")).toBeVisible()
    expect(approvals).toHaveLength(1)
  })

  test("a refused approval shows the reason", async ({ page }) => {
    await mockQueue(page)
    await page.route(APPROVE, (route) =>
      json(route, 409, {
        detail:
          "The new size is out of stock. Reject the exchange or wait for stock.",
      })
    )
    await page.goto("/agent/requests")
    const row = page.getByTestId("request-row")
    await row.getByRole("button", { name: "Approve" }).click()
    await expect(row.getByRole("alert")).toContainText("out of stock")
    await expect(row.getByRole("button", { name: "Approve" })).toBeEnabled()
  })

  test("rejecting asks for an optional reason", async ({ page }) => {
    await mockQueue(page)
    const bodies: unknown[] = []
    await page.route(REJECT, (route) => {
      bodies.push(route.request().postDataJSON())
      return json(route, 200, {
        ...summary({
          status: "rejected",
          decided_at: NOW,
          decision_note: "Tags removed",
        }),
        history: [],
      })
    })
    await page.goto("/agent/requests")
    const row = page.getByTestId("request-row")
    await row.getByRole("button", { name: "Reject…" }).click()
    const reason = row.getByLabel("Reason for the customer (optional)")
    await expect(reason).toBeVisible()
    await row.getByRole("button", { name: "Cancel" }).click()
    await expect(reason).toHaveCount(0)

    await row.getByRole("button", { name: "Reject…" }).click()
    await reason.fill("  Tags removed  ")
    await reason.press("Tab")
    await row.getByRole("button", { name: "Reject request" }).click()
    await expect.poll(() => bodies.length).toBe(1)
    expect(bodies[0]).toEqual({ note: "Tags removed" })
  })

  test("shows loading, empty and error states", async ({ page }) => {
    await mockSession(page, "admin")
    const hold = gate()
    let fail = true
    await page.route(QUEUE, async (route) => {
      await hold.promise
      return fail
        ? json(route, 500, { detail: "Internal server error" })
        : json(route, 200, page_([]))
    })
    await page.goto("/agent/requests")
    await expect(page.getByText("Loading requests…")).toBeVisible()
    hold.release()
    await expect(page.getByText("Couldn't load requests")).toBeVisible()
    await expectAccessible(page)
    fail = false
    await page.getByRole("button", { name: /try again/i }).click()
    await expect(page.getByText("No pending requests")).toBeVisible()
    await expectAccessible(page)
  })
})
