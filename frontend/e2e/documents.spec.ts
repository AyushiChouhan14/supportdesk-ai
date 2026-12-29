import { expect, test, type Page } from "@playwright/test"

import { expectAccessible, gate, json, mockSession } from "./helpers"

const LIST = /\/api\/documents$/
const REPROCESS = /\/api\/documents\/([^/]+)\/reprocess$/
const ONE = /\/api\/documents\/([^/?]+)$/

type Doc = ReturnType<typeof doc>

function doc(overrides: Record<string, unknown> = {}) {
  return {
    id: "d-1",
    title: "Return policy",
    filename: "return-policy.md",
    kind: "markdown" as const,
    size_bytes: 2048,
    status: "ready" as string,
    error: null as string | null,
    attempts: 1,
    chunk_count: 6,
    created_at: "2026-12-26T09:00:00Z",
    updated_at: "2026-12-26T09:01:00Z",
    processed_at: "2026-12-26T09:01:00Z" as string | null,
    ...overrides,
  }
}

type Upload = { contentType: string | null; auth: string | null; body: string }

/** A small in-memory documents API. Tests read and change `state` directly. */
async function mockDocuments(page: Page, initial: Doc[] = []) {
  const state = {
    docs: [...initial],
    uploads: [] as Upload[],
    deleted: [] as string[],
    reprocessed: [] as string[],
    listCalls: 0,
  }
  await page.route(LIST, async (route) => {
    const request = route.request()
    if (request.method() === "GET") {
      state.listCalls += 1
      return json(route, 200, state.docs)
    }
    const body = request.postDataBuffer()?.toString("latin1") ?? ""
    state.uploads.push({
      contentType: await request.headerValue("content-type"),
      auth: await request.headerValue("authorization"),
      body,
    })
    const filename = /filename="([^"]+)"/.exec(body)?.[1] ?? "upload.md"
    const existing = state.docs.find((d) => d.filename === filename)
    if (existing) {
      return json(route, 200, { document: existing, duplicate: true })
    }
    const created = doc({
      id: `d-${state.docs.length + 1}`,
      title: filename.replace(/\.[^.]+$/, "").replace(/-/g, " "),
      filename,
      status: "queued",
      chunk_count: 0,
      processed_at: null,
      attempts: 0,
    })
    state.docs = [created, ...state.docs]
    return json(route, 201, { document: created, duplicate: false })
  })
  await page.route(REPROCESS, (route) => {
    const id = REPROCESS.exec(route.request().url())![1]
    state.reprocessed.push(id)
    state.docs = state.docs.map((d) =>
      d.id === id ? { ...d, status: "queued", error: null, attempts: 0 } : d
    )
    return json(
      route,
      202,
      state.docs.find((d) => d.id === id)
    )
  })
  await page.route(ONE, (route) => {
    if (route.request().method() !== "DELETE") return route.fallback()
    const id = ONE.exec(route.request().url())![1]
    state.deleted.push(id)
    state.docs = state.docs.filter((d) => d.id !== id)
    return route.fulfill({ status: 204 })
  })
  return state
}

function row(page: Page, title: string) {
  return page.getByTestId("document-row").filter({ hasText: title })
}

async function open(page: Page) {
  await page.goto("/admin/documents")
  await expect(
    page.getByRole("heading", { name: "Documents", level: 1 })
  ).toBeVisible()
}

test.describe("admin documents", () => {
  test("shows an empty state", async ({ page }) => {
    await mockSession(page, "admin")
    await mockDocuments(page)
    await open(page)
    await expect(page.getByText("No documents yet")).toBeVisible()
    await expectAccessible(page)
  })

  test("shows loading, then documents with their status", async ({ page }) => {
    await mockSession(page, "admin")
    const hold = gate()
    await page.route(LIST, async (route) => {
      await hold.promise
      return json(route, 200, [
        doc(),
        doc({
          id: "d-2",
          title: "Scanned terms",
          filename: "terms.pdf",
          kind: "pdf",
          status: "failed",
          error: "No text found in this PDF.",
          chunk_count: 0,
        }),
      ])
    })
    await page.goto("/admin/documents")
    await expect(page.getByText("Loading documents…")).toBeVisible()
    hold.release()

    await expect(row(page, "Return policy")).toContainText("Ready")
    await expect(row(page, "Return policy")).toContainText("6 passages")
    await expect(row(page, "Return policy")).toContainText("Markdown · 2 KB")
    await expect(row(page, "Scanned terms")).toContainText("Failed")
    await expect(row(page, "Scanned terms")).toContainText(
      "No text found in this PDF."
    )
    await expect(
      page.getByRole("button", { name: "Retry Scanned terms" })
    ).toBeVisible()
    await expectAccessible(page)
  })

  test("shows an error with a retry", async ({ page }) => {
    await mockSession(page, "admin")
    let fail = true
    await page.route(LIST, (route) =>
      fail
        ? json(route, 500, { detail: "Something went wrong" })
        : json(route, 200, [doc()])
    )
    await page.goto("/admin/documents")
    await expect(page.getByText("Couldn't load documents")).toBeVisible()
    await expectAccessible(page)
    fail = false
    await page.getByRole("button", { name: "Try again" }).click()
    await expect(row(page, "Return policy")).toBeVisible()
  })

  test("uploads chosen files as multipart with the access token", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const state = await mockDocuments(page)
    await open(page)

    const chooser = page.waitForEvent("filechooser")
    await page.getByRole("button", { name: "Choose files" }).click()
    await (
      await chooser
    ).setFiles({
      name: "size-guide.md",
      mimeType: "text/markdown",
      buffer: Buffer.from("# Size guide\n\nS fits 36 inch chest."),
    })

    const results = page.getByRole("list", { name: "Upload results" })
    await expect(results).toContainText("size-guide.md")
    await expect(results).toContainText("Uploaded. Processing will start")
    await expect(row(page, "size guide")).toContainText("Queued")

    expect(state.uploads).toHaveLength(1)
    expect(state.uploads[0].contentType).toMatch(
      /^multipart\/form-data; boundary=/
    )
    expect(state.uploads[0].auth).toBe("Bearer access-admin")
    expect(state.uploads[0].body).toContain('name="file"')
    expect(state.uploads[0].body).toContain("S fits 36 inch chest.")
  })

  test("uploads files dropped on the drop zone", async ({ page }) => {
    await mockSession(page, "admin")
    const state = await mockDocuments(page)
    await open(page)

    const dropzone = page.getByTestId("dropzone")
    const dataTransfer = await page.evaluateHandle(() => {
      const transfer = new DataTransfer()
      transfer.items.add(
        new File(["Shipping is free."], "shipping.txt", { type: "text/plain" })
      )
      transfer.items.add(
        new File(["# FAQ\n\nAnswers."], "faq.md", { type: "text/markdown" })
      )
      return transfer
    })
    await dropzone.dispatchEvent("dragenter", { dataTransfer })
    await expect(dropzone).toHaveAttribute("data-dragging", "true")
    await dropzone.dispatchEvent("drop", { dataTransfer })
    await expect(dropzone).not.toHaveAttribute("data-dragging")

    await expect(row(page, "shipping")).toContainText("Queued")
    await expect(row(page, "faq")).toContainText("Queued")
    expect(
      state.uploads.map((u) => /filename="([^"]+)"/.exec(u.body)?.[1])
    ).toEqual(["shipping.txt", "faq.md"])
  })

  test("rejects unsupported and oversized files before uploading", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const state = await mockDocuments(page)
    await open(page)

    await page.locator('input[type="file"]').setInputFiles([
      {
        name: "notes.docx",
        mimeType: "application/octet-stream",
        buffer: Buffer.from("PK"),
      },
      {
        name: "huge.txt",
        mimeType: "text/plain",
        buffer: Buffer.alloc(5 * 1024 * 1024 + 1, "a"),
      },
    ])

    const results = page.getByRole("list", { name: "Upload results" })
    await expect(results).toContainText(
      "Upload a PDF, Markdown (.md) or text (.txt) file."
    )
    await expect(results).toContainText("Files can be at most 5 MB.")
    expect(state.uploads).toHaveLength(0)
  })

  test("reports duplicates and server-side validation errors", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    await mockDocuments(page, [doc()])
    await open(page)

    const input = page.locator('input[type="file"]')
    await input.setInputFiles({
      name: "return-policy.md",
      mimeType: "text/markdown",
      buffer: Buffer.from("# Returns"),
    })
    await expect(
      page.getByRole("list", { name: "Upload results" })
    ).toContainText("Already uploaded. Kept the existing copy.")
    await expect(page.getByTestId("document-row")).toHaveCount(1)

    await page.route(LIST, (route) =>
      route.request().method() === "POST"
        ? json(route, 422, {
            detail: "This file has a .pdf name but isn't a PDF.",
          })
        : route.fallback()
    )
    await input.setInputFiles({
      name: "fake.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.from("not a pdf"),
    })
    await expect(
      page.getByRole("list", { name: "Upload results" })
    ).toContainText("This file has a .pdf name but isn't a PDF.")
  })

  test("polls while processing and announces when a document is ready", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const state = await mockDocuments(page, [
      doc({ status: "queued", chunk_count: 0, processed_at: null }),
    ])
    await open(page)
    await expect(row(page, "Return policy")).toContainText("Queued")

    state.docs = [{ ...state.docs[0], status: "processing" }]
    await expect(row(page, "Return policy")).toContainText("Processing", {
      timeout: 5000,
    })

    state.docs = [{ ...state.docs[0], status: "ready", chunk_count: 7 }]
    await expect(row(page, "Return policy")).toContainText("Ready", {
      timeout: 5000,
    })
    await expect(row(page, "Return policy")).toContainText("7 passages")
    await expect(
      page.getByRole("status").filter({ hasText: "Return policy is ready." })
    ).toHaveCount(1)

    // Nothing left in progress, so polling stops.
    const calls = state.listCalls
    await page.waitForTimeout(3000)
    expect(state.listCalls).toBe(calls)
  })

  test("retries a failed document", async ({ page }) => {
    await mockSession(page, "admin")
    const state = await mockDocuments(page, [
      doc({
        status: "failed",
        error: "Processing failed after several attempts.",
      }),
    ])
    await open(page)

    await page.getByRole("button", { name: "Retry Return policy" }).click()

    await expect(row(page, "Return policy")).toContainText("Queued")
    await expect(row(page, "Return policy")).not.toContainText(
      "Processing failed"
    )
    expect(state.reprocessed).toEqual(["d-1"])
  })

  test("shows why a retry was refused", async ({ page }) => {
    await mockSession(page, "admin")
    await mockDocuments(page, [doc()])
    await page.route(REPROCESS, (route) =>
      json(route, 409, { detail: "This document is already being processed" })
    )
    await open(page)

    await page.getByRole("button", { name: "Reprocess Return policy" }).click()
    await expect(row(page, "Return policy").getByRole("alert")).toHaveText(
      "This document is already being processed"
    )
  })

  test("deletes only after confirmation, by keyboard", async ({ page }) => {
    await mockSession(page, "admin")
    const state = await mockDocuments(page, [
      doc(),
      doc({ id: "d-2", title: "Size guide", filename: "size-guide.md" }),
    ])
    await open(page)

    const deleteButton = page.getByRole("button", {
      name: "Delete Return policy",
    })
    await deleteButton.focus()
    await page.keyboard.press("Enter")
    await expect(row(page, "Return policy")).toContainText(
      "Delete this document?"
    )
    await expect(page.getByRole("button", { name: "Cancel" })).toBeFocused()
    await page.keyboard.press("Enter")
    await expect(deleteButton).toBeFocused()
    expect(state.deleted).toEqual([])

    await deleteButton.click()
    await row(page, "Return policy")
      .getByRole("button", { name: "Delete", exact: true })
      .click()

    await expect(row(page, "Return policy")).toHaveCount(0)
    await expect(row(page, "Size guide")).toBeVisible()
    await expect(
      page.getByRole("status").filter({ hasText: "Return policy deleted." })
    ).toHaveCount(1)
    expect(state.deleted).toEqual(["d-1"])
  })

  test("the file picker opens from the keyboard", async ({ page }) => {
    await mockSession(page, "admin")
    await mockDocuments(page)
    await open(page)

    await page.getByRole("button", { name: "Choose files" }).focus()
    const chooser = page.waitForEvent("filechooser")
    await page.keyboard.press("Enter")
    expect((await chooser).isMultiple()).toBe(true)
  })

  test("admins reach documents from the overview", async ({ page }) => {
    await mockSession(page, "admin")
    await mockDocuments(page)
    await page.goto("/admin")
    await page.getByRole("link", { name: "Manage documents" }).click()
    await expect(page).toHaveURL(/\/admin\/documents$/)
  })

  for (const role of ["agent", "customer"] as const) {
    test(`${role} is refused`, async ({ page }) => {
      await mockSession(page, role)
      const state = await mockDocuments(page)
      await page.goto("/admin/documents")
      await expect(
        page.getByRole("heading", {
          name: "You don't have access to this page",
        })
      ).toBeVisible()
      expect(state.listCalls).toBe(0)
    })
  }
})
