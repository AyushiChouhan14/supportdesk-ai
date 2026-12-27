import {
  expect,
  test,
  type Page,
  type Request,
  type Route,
} from "@playwright/test"

type Role = "customer" | "agent" | "admin"

const tenant = { id: "t-1", name: "Drapeo", slug: "drapeo" }

function session(role: Role, accessToken = `access-${role}`) {
  return {
    access_token: accessToken,
    token_type: "bearer",
    expires_in: 900,
    user: { id: `u-${role}`, email: `${role}@drapeo.demo`, role, tenant },
  }
}

function json(
  route: Route,
  status: number,
  body: unknown,
  headers: Record<string, string> = {}
) {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers,
    body: JSON.stringify(body),
  })
}

/** Mocks the refresh endpoint. `current` is read on every call so tests can change it. */
async function mockSession(page: Page, initial: Role | null) {
  const state = { current: initial, refreshCalls: 0 }
  await page.route("**/api/auth/refresh", (route) => {
    state.refreshCalls += 1
    return state.current
      ? json(route, 200, session(state.current))
      : json(route, 401, {
          detail: "Your session has ended. Please sign in again.",
        })
  })
  return state
}

async function fillLogin(
  page: Page,
  store: string,
  email: string,
  password: string
) {
  await page.getByLabel("Store ID").fill(store)
  await page.getByLabel("Email").fill(email)
  await page.getByLabel("Password").fill(password)
}

test.describe("login", () => {
  test("signs a customer in and lands on their account page", async ({
    page,
  }) => {
    await mockSession(page, null)
    let loginBody: Record<string, unknown> = {}
    await page.route("**/api/auth/login", async (route) => {
      loginBody = route.request().postDataJSON()
      await json(route, 200, session("customer"))
    })

    await page.goto("/login")
    await fillLogin(page, "Drapeo", "customer@drapeo.demo", "a-good-password")
    await page.getByRole("button", { name: "Sign in" }).click()

    await expect(page).toHaveURL(/\/account$/)
    await expect(
      page.getByRole("heading", { name: "My account" })
    ).toBeVisible()
    await expect(
      page.getByText("Signed in as customer@drapeo.demo at Drapeo.")
    ).toBeVisible()
    expect(loginBody).toEqual({
      tenant_slug: "drapeo",
      email: "customer@drapeo.demo",
      password: "a-good-password",
    })
  })

  test("shows a generic error for a wrong password and clears the field", async ({
    page,
  }) => {
    await mockSession(page, null)
    await page.route("**/api/auth/login", (route) =>
      json(route, 401, { detail: "Invalid tenant, email or password" })
    )

    await page.goto("/login")
    await fillLogin(page, "drapeo", "customer@drapeo.demo", "wrong-password")
    await page.getByRole("button", { name: "Sign in" }).click()

    await expect(page.getByRole("main").getByRole("alert")).toHaveText(
      "Invalid tenant, email or password"
    )
    await expect(page.getByLabel("Password")).toHaveValue("")
    await expect(page).toHaveURL(/\/login$/)
  })

  test("explains when sign-in is rate limited", async ({ page }) => {
    await mockSession(page, null)
    await page.route("**/api/auth/login", (route) =>
      json(
        route,
        429,
        { detail: "Too many attempts. Try again later." },
        { "Retry-After": "840" }
      )
    )

    await page.goto("/login")
    await fillLogin(page, "drapeo", "customer@drapeo.demo", "whatever")
    await page.getByRole("button", { name: "Sign in" }).click()

    await expect(page.getByRole("main").getByRole("alert")).toHaveText(
      "Too many attempts. Try again in 14 min."
    )
  })

  test("validates fields before calling the API", async ({ page }) => {
    await mockSession(page, null)
    let called = false
    await page.route("**/api/auth/login", (route) => {
      called = true
      return json(route, 500, {})
    })

    await page.goto("/login")
    await page.getByRole("button", { name: "Sign in" }).click()

    await expect(page.getByText("Enter your store ID")).toBeVisible()
    await expect(page.getByText("Enter your email")).toBeVisible()
    await expect(page.getByText("Enter your password")).toBeVisible()
    await expect(page.getByLabel("Store ID")).toHaveAttribute(
      "aria-invalid",
      "true"
    )
    expect(called).toBe(false)
  })

  test("can be completed with the keyboard alone", async ({ page }) => {
    await mockSession(page, null)
    await page.route("**/api/auth/login", (route) =>
      json(route, 200, session("agent"))
    )

    await page.goto("/login")
    await page.getByLabel("Store ID").focus()
    await page.keyboard.type("drapeo")
    await page.keyboard.press("Tab")
    await page.keyboard.type("agent@drapeo.demo")
    await page.keyboard.press("Tab")
    await page.keyboard.type("a-good-password")
    await page.keyboard.press("Enter")

    await expect(page).toHaveURL(/\/agent$/)
  })

  test("returns to the requested page but ignores off-site redirects", async ({
    page,
  }) => {
    await mockSession(page, null)
    await page.route("**/api/auth/login", (route) =>
      json(route, 200, session("admin"))
    )

    await page.goto("/login?next=%2F%2Fevil.example")
    await fillLogin(page, "drapeo", "admin@drapeo.demo", "a-good-password")
    await page.getByRole("button", { name: "Sign in" }).click()
    await expect(page).toHaveURL(/\/admin$/)
  })
})

test.describe("signup", () => {
  test("creates a customer account without sending a role", async ({
    page,
  }) => {
    await mockSession(page, null)
    let body: Record<string, unknown> = {}
    await page.route("**/api/auth/register", async (route) => {
      body = route.request().postDataJSON()
      await json(route, 201, session("customer"))
    })

    await page.goto("/signup?store=drapeo")
    await expect(page.getByLabel("Store ID")).toHaveValue("drapeo")
    await page.getByLabel("Email").fill("customer@drapeo.demo")
    await page.getByLabel("Password", { exact: true }).fill("a-long-password-1")
    await page.getByLabel("Confirm password").fill("a-long-password-1")
    await page.getByRole("button", { name: "Create account" }).click()

    await expect(page).toHaveURL(/\/account$/)
    expect(body).toEqual({
      tenant_slug: "drapeo",
      email: "customer@drapeo.demo",
      password: "a-long-password-1",
    })
  })

  test("checks password length and confirmation", async ({ page }) => {
    await mockSession(page, null)
    await page.goto("/signup")
    await page.getByLabel("Store ID").fill("drapeo")
    await page.getByLabel("Email").fill("customer@drapeo.demo")
    await page.getByLabel("Password", { exact: true }).fill("short")
    await page.getByLabel("Confirm password").fill("different")
    await page.getByRole("button", { name: "Create account" }).click()

    await expect(page.getByText("Use at least 12 characters")).toBeVisible()
    await expect(page.getByText("Passwords do not match")).toBeVisible()
  })

  test("shows the server error when the email is taken", async ({ page }) => {
    await mockSession(page, null)
    await page.route("**/api/auth/register", (route) =>
      json(route, 409, { detail: "An account with this email already exists" })
    )

    await page.goto("/signup")
    await page.getByLabel("Store ID").fill("drapeo")
    await page.getByLabel("Email").fill("customer@drapeo.demo")
    await page.getByLabel("Password", { exact: true }).fill("a-long-password-1")
    await page.getByLabel("Confirm password").fill("a-long-password-1")
    await page.getByRole("button", { name: "Create account" }).click()

    await expect(
      page.getByText("An account with this email already exists.")
    ).toBeVisible()
    await expect(page.getByLabel("Email")).toHaveAttribute(
      "aria-invalid",
      "true"
    )
  })
})

test.describe("role layouts", () => {
  test("sends anonymous visitors to login and back after signing in", async ({
    page,
  }) => {
    await mockSession(page, null)
    await page.route("**/api/auth/login", (route) =>
      json(route, 200, session("admin"))
    )

    await page.goto("/admin")
    await expect(page).toHaveURL(/\/login\?next=%2Fadmin$/)
    await fillLogin(page, "drapeo", "admin@drapeo.demo", "a-good-password")
    await page.getByRole("button", { name: "Sign in" }).click()

    await expect(page).toHaveURL(/\/admin$/)
    await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible()
  })

  for (const [role, path] of [
    ["customer", "/admin"],
    ["customer", "/agent"],
    ["agent", "/admin"],
    ["agent", "/admin/agents"],
    ["admin", "/account"],
  ] as const) {
    test(`${role} is refused on ${path}`, async ({ page }) => {
      await mockSession(page, role)
      await page.goto(path)
      await expect(
        page.getByRole("heading", {
          name: "You don't have access to this page",
        })
      ).toBeVisible()
      await page.getByRole("link", { name: "Go to your home page" }).click()
      await expect(page).not.toHaveURL(new RegExp(`${path}$`))
    })
  }

  test("admins can open the agent queue", async ({ page }) => {
    await mockSession(page, "admin")
    await page.goto("/agent")
    await expect(
      page.getByRole("heading", { name: "Ticket queue" })
    ).toBeVisible()
    await expect(page.getByText("No open tickets")).toBeVisible()
  })

  test("shows the session check while it is in flight", async ({ page }) => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    await page.route("**/api/auth/refresh", async (route) => {
      await gate
      await json(route, 200, session("agent"))
    })

    await page.goto("/agent")
    await expect(page.getByRole("main").getByRole("status")).toHaveText(
      "Checking your session…"
    )
    release()
    await expect(
      page.getByRole("heading", { name: "Ticket queue" })
    ).toBeVisible()
  })

  test("shows an error with retry when the session check fails", async ({
    page,
  }) => {
    let fail = true
    await page.route("**/api/auth/refresh", (route) =>
      fail
        ? json(route, 500, { detail: "boom" })
        : json(route, 200, session("customer"))
    )

    await page.goto("/account")
    const alert = page.getByRole("main").getByRole("alert")
    await expect(alert).toContainText("We couldn't check your session")
    fail = false
    await alert.getByRole("button", { name: "Try again" }).click()
    await expect(
      page.getByRole("heading", { name: "My account" })
    ).toBeVisible()
  })

  test("sign out revokes the session and returns to login", async ({
    page,
  }) => {
    const state = await mockSession(page, "customer")
    let logoutCalls = 0
    await page.route("**/api/auth/logout", (route) => {
      logoutCalls += 1
      state.current = null
      return route.fulfill({ status: 204 })
    })

    await page.goto("/account")
    await page.getByRole("button", { name: "Sign out" }).click()
    await expect(page).toHaveURL(/\/login/)
    expect(logoutCalls).toBe(1)

    await page.goto("/account")
    await expect(page).toHaveURL(/\/login\?next=%2Faccount$/)
  })
})

test.describe("admin agents page", () => {
  test("lists, empties and creates agents with the bearer token", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    const agents: { id: string; email: string; role: "agent" }[] = []
    const authHeaders: (string | undefined)[] = []
    await page.route("**/api/admin/agents", async (route) => {
      const request: Request = route.request()
      authHeaders.push(
        (await request.headerValue("authorization")) ?? undefined
      )
      if (request.method() === "POST") {
        const { email } = request.postDataJSON() as { email: string }
        const agent = {
          id: `a-${agents.length}`,
          email,
          role: "agent" as const,
        }
        agents.push(agent)
        return json(route, 201, agent)
      }
      return json(route, 200, agents)
    })

    await page.goto("/admin/agents")
    await expect(page.getByText("No agents yet")).toBeVisible()

    await page.getByLabel("Email").fill("new-agent@drapeo.demo")
    await page.getByLabel("Temporary password").fill("a-long-password-1")
    await page.getByRole("button", { name: "Add agent" }).click()

    await expect(
      page.getByRole("main").getByRole("status").filter({ hasText: "Added" })
    ).toHaveText("Added new-agent@drapeo.demo.")
    const list = page.getByRole("region", { name: "Current agents" })
    await expect(list.getByText("new-agent@drapeo.demo")).toBeVisible()
    await expect(page.getByLabel("Email")).toHaveValue("")
    expect(authHeaders.every((value) => value === "Bearer access-admin")).toBe(
      true
    )
  })

  test("shows a loading state and then an error with retry", async ({
    page,
  }) => {
    await mockSession(page, "admin")
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    let fail = true
    await page.route("**/api/admin/agents", async (route) => {
      await gate
      return fail
        ? json(route, 500, { detail: "Internal server error" })
        : json(route, 200, [
            { id: "a-1", email: "agent@drapeo.demo", role: "agent" },
          ])
    })

    await page.goto("/admin/agents")
    await expect(page.getByText("Loading agents…")).toBeVisible()
    release()
    const alert = page.getByRole("main").getByRole("alert")
    await expect(alert).toContainText("Couldn't load agents")
    fail = false
    await alert.getByRole("button", { name: "Try again" }).click()
    await expect(page.getByText("agent@drapeo.demo")).toBeVisible()
  })

  test("refreshes an expired access token and retries once", async ({
    page,
  }) => {
    let refreshCount = 0
    await page.route("**/api/auth/refresh", (route) => {
      refreshCount += 1
      return json(route, 200, session("admin", `access-${refreshCount}`))
    })
    await page.route("**/api/admin/agents", async (route) => {
      const auth = await route.request().headerValue("authorization")
      return auth === "Bearer access-1"
        ? json(route, 401, { detail: "Access token expired" })
        : json(route, 200, [])
    })

    await page.goto("/admin/agents")
    await expect(page.getByText("No agents yet")).toBeVisible()
    expect(refreshCount).toBe(2)
  })

  test("shows a duplicate email on the field", async ({ page }) => {
    await mockSession(page, "admin")
    await page.route("**/api/admin/agents", (route) =>
      route.request().method() === "POST"
        ? json(route, 409, {
            detail: "An account with this email already exists",
          })
        : json(route, 200, [])
    )

    await page.goto("/admin/agents")
    await page.getByLabel("Email").fill("agent@drapeo.demo")
    await page.getByLabel("Temporary password").fill("a-long-password-1")
    await page.getByRole("button", { name: "Add agent" }).click()
    await expect(
      page.getByText("An account with this email already exists.")
    ).toBeVisible()
  })
})

for (const path of ["/login", "/signup", "/admin/agents"]) {
  test(`${path} does not overflow horizontally`, async ({ page }) => {
    await mockSession(page, path.startsWith("/admin") ? "admin" : null)
    await page.route("**/api/admin/agents", (route) => json(route, 200, []))
    await page.goto(path)
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible()
    const overflow = await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth
    )
    expect(overflow).toBeLessThanOrEqual(0)
  })
}
