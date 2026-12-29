import { expect, test, type Page } from "@playwright/test"

import { expectAccessible, gate, json, mockSession } from "./helpers"

const PRODUCTS_LIST = /\/api\/products(\?.*)?$/
const PRODUCT_DETAIL = /\/api\/products\/[^/?]+$/
const ORDERS_LIST = /\/api\/orders$/
const ORDER_DETAIL = /\/api\/orders\/[^/?]+$/

function product(index: number, overrides: Record<string, unknown> = {}) {
  return {
    id: `p-${index}`,
    sku: `DRP-${index}`,
    name: `Product ${String(index).padStart(2, "0")}`,
    category: "kurtas",
    price_paise: 149_900,
    image_url: "/products/kurtas.svg",
    in_stock: true,
    ...overrides,
  }
}

function productPage(total: number, offset = 0, limit = 24) {
  const count = Math.max(0, Math.min(limit, total - offset))
  return {
    items: Array.from({ length: count }, (_, i) => product(offset + i + 1)),
    total,
    limit,
    offset,
  }
}

const productDetail = {
  ...product(1, { name: "Cotton Straight Kurta" }),
  description: "Breathable cotton kurta with a straight cut.",
  variants: [
    { id: "v-1", size: "S", colour: "Indigo", stock: 8 },
    { id: "v-2", size: "M", colour: "Indigo", stock: 2 },
    { id: "v-3", size: "L", colour: "Indigo", stock: 0 },
    { id: "v-4", size: "M", colour: "Ivory", stock: 5 },
  ],
}

const orders = [
  {
    id: "o-shipped",
    order_number: "DRP-10005",
    status: "shipped",
    total_paise: 159_900,
    placed_at: "2026-12-25T09:00:00Z",
    delivered_at: null,
    item_count: 1,
    preview_name: "Oxford Cotton Shirt",
    preview_image_url: "/products/shirts.svg",
  },
  {
    id: "o-delivered",
    order_number: "DRP-10001",
    status: "delivered",
    total_paise: 199_800,
    placed_at: "2026-12-18T10:00:00Z",
    delivered_at: "2026-12-22T10:00:00Z",
    item_count: 2,
    preview_name: "Cotton Straight Kurta",
    preview_image_url: "/products/kurtas.svg",
  },
]

const shippedOrder = {
  id: "o-shipped",
  order_number: "DRP-10005",
  status: "shipped",
  total_paise: 319_800,
  placed_at: "2026-12-25T09:00:00Z",
  delivered_at: null,
  cancelled_at: null,
  items: [
    {
      id: "i-1",
      product_id: "p-1",
      product_name: "Oxford Cotton Shirt",
      category: "shirts",
      image_url: "/products/shirts.svg",
      size: "M",
      colour: "Sky",
      quantity: 2,
      price_paise: 159_900,
      line_total_paise: 319_800,
    },
  ],
  timeline: [
    { status: "placed", reached: true, at: "2026-12-25T09:00:00Z" },
    { status: "packed", reached: true, at: "2026-12-25T17:00:00Z" },
    { status: "shipped", reached: true, at: "2026-12-26T11:00:00Z" },
    { status: "out_for_delivery", reached: false, at: null },
    { status: "delivered", reached: false, at: null },
  ],
}

const cancelledOrder = {
  ...shippedOrder,
  id: "o-cancelled",
  order_number: "DRP-10008",
  status: "cancelled",
  cancelled_at: "2026-12-17T14:00:00Z",
  timeline: [
    { status: "placed", reached: true, at: "2026-12-17T10:00:00Z" },
    { status: "cancelled", reached: true, at: "2026-12-17T14:00:00Z" },
  ],
}

async function mockProducts(page: Page, total = 30) {
  const requests: { url: URL; auth: string | null }[] = []
  await page.route(PRODUCTS_LIST, async (route) => {
    const url = new URL(route.request().url())
    requests.push({
      url,
      auth: await route.request().headerValue("authorization"),
    })
    const offset = Number(url.searchParams.get("offset") ?? 0)
    return json(route, 200, productPage(total, offset))
  })
  return requests
}

test.describe("product grid", () => {
  test("lists products with prices, stock and the bearer token", async ({
    page,
  }) => {
    await mockSession(page, "customer")
    await page.route(PRODUCTS_LIST, (route) =>
      json(route, 200, {
        items: [
          product(1, { name: "Cotton Straight Kurta" }),
          product(2, {
            name: "Denim Overshirt",
            category: "shirts",
            price_paise: 219_900,
            image_url: "/products/shirts.svg",
            in_stock: false,
          }),
        ],
        total: 2,
        limit: 24,
        offset: 0,
      })
    )
    const requests: (string | null)[] = []
    page.on("request", async (request) => {
      if (PRODUCTS_LIST.test(request.url()))
        requests.push(await request.headerValue("authorization"))
    })

    await page.goto("/products")
    await expect(page.getByRole("heading", { name: "Shop" })).toBeVisible()
    const grid = page.getByRole("main").getByRole("list")
    const kurta = grid.getByRole("link", { name: /Cotton Straight Kurta/ })
    await expect(kurta).toContainText("₹1,499")
    await expect(kurta).toHaveAttribute("href", "/products/p-1")
    const shirt = grid.getByRole("link", { name: /Denim Overshirt/ })
    await expect(shirt).toContainText("₹2,199")
    await expect(shirt).toContainText("Out of stock")
    await expect(kurta).not.toContainText("Out of stock")
    expect(requests).toContain("Bearer access-customer")
  })

  test("pages through the catalogue", async ({ page }) => {
    await mockSession(page, "customer")
    const requests = await mockProducts(page, 30)

    await page.goto("/products")
    await expect(page.getByText("Showing 1–24 of 30 products")).toBeVisible()
    await expect(page.getByText("Page 1 of 2")).toBeVisible()
    await page.getByRole("link", { name: "Next" }).click()

    await expect(page).toHaveURL(/\/products\?page=2$/)
    await expect(page.getByText("Showing 25–30 of 30 products")).toBeVisible()
    await expect(page.getByRole("link", { name: /Product 30/ })).toBeVisible()
    const last = requests.at(-1)?.url
    expect(last?.searchParams.get("offset")).toBe("24")
    expect(last?.searchParams.get("limit")).toBe("24")
  })

  test("shows loading, then an error with retry", async ({ page }) => {
    await mockSession(page, "customer")
    const pending = gate()
    let fail = true
    await page.route(PRODUCTS_LIST, async (route) => {
      await pending.promise
      return fail
        ? json(route, 500, { detail: "Internal server error" })
        : json(route, 200, productPage(1))
    })

    await page.goto("/products")
    await expect(page.getByText("Loading products…")).toBeVisible()
    pending.release()
    const alert = page.getByRole("main").getByRole("alert")
    await expect(alert).toContainText("Couldn't load products")
    await expectAccessible(page)
    fail = false
    await alert.getByRole("button", { name: "Try again" }).click()
    await expect(page.getByRole("link", { name: /Product 01/ })).toBeVisible()
  })

  test("shows an empty catalogue", async ({ page }) => {
    await mockSession(page, "customer")
    await mockProducts(page, 0)
    await page.goto("/products")
    await expect(page.getByText("No products yet")).toBeVisible()
    await expectAccessible(page)
  })

  test("agents can browse products from their navigation", async ({ page }) => {
    await mockSession(page, "agent")
    await mockProducts(page, 3)
    await page.goto("/agent")
    await page
      .getByRole("navigation", { name: "Main" })
      .getByRole("link", { name: "Products" })
      .click()
    await expect(page).toHaveURL(/\/products$/)
    await expect(page.getByRole("link", { name: /Product 03/ })).toBeVisible()
  })
})

test.describe("product page", () => {
  test("shows details and stock per size", async ({ page }) => {
    await mockSession(page, "customer")
    await mockProducts(page, 3)
    await page.route(PRODUCT_DETAIL, (route) => json(route, 200, productDetail))

    await page.goto("/products/p-1")
    await expect(
      page.getByRole("heading", { level: 1, name: "Cotton Straight Kurta" })
    ).toBeVisible()
    await expect(page.getByText("₹1,499")).toBeVisible()
    await expect(page.getByText("Breathable cotton kurta")).toBeVisible()
    await expect(page.getByRole("heading", { name: "Indigo" })).toBeVisible()
    await expect(page.getByRole("heading", { name: "Ivory" })).toBeVisible()
    await expect(page.getByText("Only 2 left")).toBeVisible()
    await expect(page.getByText("Sold out")).toBeVisible()
    await page.getByRole("link", { name: "All products" }).click()
    await expect(page).toHaveURL(/\/products$/)
  })

  test("shows not found for a product outside this store", async ({ page }) => {
    await mockSession(page, "customer")
    await page.route(PRODUCT_DETAIL, (route) =>
      json(route, 404, { detail: "Product not found" })
    )
    await page.goto("/products/p-other-tenant")
    await expect(
      page.getByRole("heading", { name: "Product not found" })
    ).toBeVisible()
    await expect(
      page.getByRole("link", { name: "Browse all products" })
    ).toBeVisible()
  })
})

test.describe("my orders", () => {
  test("lists orders newest first and opens one", async ({ page }) => {
    await mockSession(page, "customer")
    await page.route(ORDERS_LIST, (route) => json(route, 200, orders))
    await page.route(ORDER_DETAIL, (route) => json(route, 200, shippedOrder))

    await page.goto("/orders")
    await expect(page.getByRole("heading", { name: "My orders" })).toBeVisible()
    const rows = page.getByRole("main").getByRole("listitem")
    await expect(rows).toHaveCount(2)
    await expect(rows.first()).toContainText("Order DRP-10005")
    await expect(rows.first()).toContainText("Shipped")
    await expect(rows.first()).toContainText("₹1,599")
    await expect(rows.nth(1)).toContainText("Delivered 22 Dec 2026")
    await expect(rows.nth(1)).toContainText("2 items")

    await rows.first().getByRole("link").click()
    await expect(page).toHaveURL(/\/orders\/o-shipped$/)
    await expect(
      page.getByRole("heading", { level: 1, name: "Order DRP-10005" })
    ).toBeVisible()
  })

  test("order detail shows items, total and a status timeline", async ({
    page,
  }) => {
    await mockSession(page, "customer")
    await page.route(ORDER_DETAIL, (route) => json(route, 200, shippedOrder))

    await page.goto("/orders/o-shipped")
    const items = page.getByRole("region", { name: "Items" })
    await expect(items).toContainText("Oxford Cotton Shirt")
    await expect(items).toContainText("Size M · Sky · Qty 2")
    await expect(items).toContainText("₹1,599 each")
    await expect(items).toContainText("₹3,198")

    const timeline = page.getByRole("list", { name: "Order progress" })
    const steps = timeline.getByRole("listitem")
    await expect(steps).toHaveText([
      /Order placed, done/,
      /Packed, done/,
      /Shipped, done/,
      /Out for delivery, not yet\s*Pending/,
      /Delivered, not yet\s*Pending/,
    ])
    await expect(timeline.locator('[aria-current="step"]')).toContainText(
      "Shipped"
    )
    await expect(steps.first().locator("time")).toHaveAttribute(
      "datetime",
      "2026-12-25T09:00:00Z"
    )
  })

  test("a cancelled order ends its timeline at the cancellation", async ({
    page,
  }) => {
    await mockSession(page, "customer")
    await page.route(ORDER_DETAIL, (route) => json(route, 200, cancelledOrder))

    await page.goto("/orders/o-cancelled")
    const steps = page
      .getByRole("list", { name: "Order progress" })
      .getByRole("listitem")
    await expect(steps).toHaveText([/Order placed, done/, /Cancelled, done/])
    await expect(steps.last()).toHaveAttribute("aria-current", "step")
  })

  test("another customer's order shows not found", async ({ page }) => {
    await mockSession(page, "customer")
    await page.route(ORDER_DETAIL, (route) =>
      json(route, 404, { detail: "Order not found" })
    )
    await page.route(ORDERS_LIST, (route) => json(route, 200, orders))

    await page.goto("/orders/o-someone-else")
    await expect(
      page.getByRole("heading", { name: "Order not found" })
    ).toBeVisible()
    await page.getByRole("link", { name: "Back to my orders" }).click()
    await expect(page).toHaveURL(/\/orders$/)
  })

  test("shows an empty state with a link to the shop", async ({ page }) => {
    await mockSession(page, "customer")
    await page.route(ORDERS_LIST, (route) => json(route, 200, []))
    await page.goto("/orders")
    await expect(page.getByText("No orders yet")).toBeVisible()
    await expectAccessible(page)
    await expect(
      page.getByRole("link", { name: "Browse products" })
    ).toHaveAttribute("href", "/products")
  })

  test("shows loading, then an error with retry", async ({ page }) => {
    await mockSession(page, "customer")
    const pending = gate()
    let fail = true
    await page.route(ORDERS_LIST, async (route) => {
      await pending.promise
      return fail
        ? json(route, 500, { detail: "Internal server error" })
        : json(route, 200, orders)
    })

    await page.goto("/orders")
    await expect(page.getByText("Loading your orders…")).toBeVisible()
    pending.release()
    const alert = page.getByRole("main").getByRole("alert")
    await expect(alert).toContainText("Couldn't load your orders")
    fail = false
    await alert.getByRole("button", { name: "Try again" }).click()
    await expect(page.getByText("Order DRP-10005")).toBeVisible()
  })

  test("can be opened with the keyboard alone", async ({ page }) => {
    await mockSession(page, "customer")
    await page.route(ORDERS_LIST, (route) => json(route, 200, orders))
    await page.route(ORDER_DETAIL, (route) => json(route, 200, shippedOrder))

    await page.goto("/orders")
    const first = page.getByRole("link", { name: /Order DRP-10005/ })
    await expect(first).toBeVisible()
    for (let i = 0; i < 20; i += 1) {
      if (await first.evaluate((el) => el === document.activeElement)) break
      await page.keyboard.press("Tab")
    }
    await expect(first).toBeFocused()
    await page.keyboard.press("Enter")
    await expect(page).toHaveURL(/\/orders\/o-shipped$/)
  })

  for (const role of ["agent", "admin"] as const) {
    test(`${role} is refused on My orders`, async ({ page }) => {
      await mockSession(page, role)
      await page.goto("/orders")
      await expect(
        page.getByRole("heading", {
          name: "You don't have access to this page",
        })
      ).toBeVisible()
    })
  }
})

for (const path of ["/products", "/products/p-1", "/orders", "/orders/o-1"]) {
  test(`${path} fits a phone and passes accessibility checks`, async ({
    page,
  }) => {
    await mockSession(page, "customer")
    await mockProducts(page, 30)
    await page.route(PRODUCT_DETAIL, (route) => json(route, 200, productDetail))
    await page.route(ORDERS_LIST, (route) => json(route, 200, orders))
    await page.route(ORDER_DETAIL, (route) => json(route, 200, shippedOrder))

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
