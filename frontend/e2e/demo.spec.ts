import { expect, test, type Page } from "@playwright/test"

import { expectAccessible, json, mockSession, session } from "./helpers"

const DEMO_PASSWORD = "demo-password-123"

function config(demo: boolean) {
  return {
    demo_mode: demo,
    store_signup: !demo,
    customer_signup: !demo,
    demo_accounts: demo
      ? [
          {
            store_name: "Drapeo",
            store_slug: "drapeo",
            email: "customer@drapeo.demo",
            role: "customer",
          },
          {
            store_name: "Drapeo",
            store_slug: "drapeo",
            email: "agent@drapeo.demo",
            role: "agent",
          },
          {
            store_name: "Saanjh Studio",
            store_slug: "saanjh",
            email: "admin@saanjh.demo",
            role: "admin",
          },
        ]
      : [],
    demo_password: demo ? DEMO_PASSWORD : null,
  }
}

async function mockConfig(page: Page, demo: boolean) {
  await page.route("**/api/public-config", (route) =>
    json(route, 200, config(demo))
  )
}

const banner = (page: Page) =>
  page.getByRole("complementary", { name: "Demo notice" })

function isHydrationError(text: string) {
  return /hydrat/i.test(text)
}

for (const path of ["/login", "/signup"] as const) {
  test(`${path} hydrates in demo mode when the config mock answers immediately`, async ({
    page,
  }) => {
    const hydrationErrors: string[] = []
    page.on("pageerror", (error) => {
      if (isHydrationError(error.message)) hydrationErrors.push(error.message)
    })
    page.on("console", (message) => {
      if (message.type() === "error" && isHydrationError(message.text()))
        hydrationErrors.push(message.text())
    })

    await mockSession(page, null)
    await mockConfig(page, true)

    // Repeat because a fast config response only sometimes wins the hydration race.
    for (let visit = 0; visit < 4; visit++) {
      await page.goto(path)
      await expect(banner(page)).toBeVisible()
      if (path === "/login") {
        await expect(
          page.getByRole("region", { name: "Demo accounts" })
        ).toBeVisible()
      } else {
        await expect(page.getByRole("status")).toContainText(
          "new accounts are turned off"
        )
      }
    }
    expect(hydrationErrors).toEqual([])
  })
}

test("a demo shows the warning banner and hides sign-up", async ({ page }) => {
  await mockSession(page, null)
  await mockConfig(page, true)
  await page.goto("/login")

  await expect(banner(page)).toContainText("Don't enter real names")
  await expect(
    page.getByRole("link", { name: "Create an account" })
  ).toHaveCount(0)

  await page.goto("/signup")
  await expect(page.getByRole("status")).toContainText(
    "new accounts are turned off"
  )
  await expect(page.getByLabel("Confirm password")).toHaveCount(0)
  await expectAccessible(page)
})

test("picking a demo account fills the form and signs in", async ({ page }) => {
  await mockSession(page, null)
  await mockConfig(page, true)
  let sent: unknown = null
  await page.route("**/api/auth/login", async (route) => {
    sent = route.request().postDataJSON()
    return json(route, 200, session("agent"))
  })
  await page.goto("/login")

  const demo = page.getByRole("region", { name: "Demo accounts" })
  await expect(demo).toContainText(DEMO_PASSWORD)
  await expectAccessible(page)
  await demo
    .getByRole("button", { name: "Use the Drapeo agent account" })
    .click()
  await expect(page.getByLabel("Store ID")).toHaveValue("drapeo")
  await expect(page.getByLabel("Email")).toHaveValue("agent@drapeo.demo")
  await expect(page.getByLabel("Password")).toBeFocused()
  await page.keyboard.press("Enter")

  await expect
    .poll(() => sent)
    .toEqual({
      tenant_slug: "drapeo",
      email: "agent@drapeo.demo",
      password: DEMO_PASSWORD,
    })
})

test("outside demo mode there is no banner and sign-up is offered", async ({
  page,
}) => {
  await mockSession(page, null)
  await mockConfig(page, false)
  await page.goto("/login")
  await expect(
    page.getByRole("link", { name: "Create an account" })
  ).toBeVisible()
  await expect(banner(page)).toHaveCount(0)
  await expect(page.getByRole("region", { name: "Demo accounts" })).toHaveCount(
    0
  )
})

test("if the config can't load, the page still works without the banner", async ({
  page,
}) => {
  await mockSession(page, null)
  await page.route("**/api/public-config", (route) =>
    json(route, 503, { detail: "down" })
  )
  await page.goto("/login")
  await expect(page.getByRole("button", { name: "Sign in" })).toBeEnabled()
  await expect(banner(page)).toHaveCount(0)
})
