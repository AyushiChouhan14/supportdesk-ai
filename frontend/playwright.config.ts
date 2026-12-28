import { defineConfig, devices } from "@playwright/test"

const PORT = 3100
const BACKEND_PORT = 3101
const baseURL = `http://127.0.0.1:${PORT}`

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL,
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  webServer: [
    {
      // Answers what the Next.js server fetches itself (the widget's frame-ancestors).
      command: `node e2e/mock-backend.mjs`,
      url: `http://127.0.0.1:${BACKEND_PORT}/health`,
      env: { MOCK_BACKEND_PORT: String(BACKEND_PORT) },
      reuseExistingServer: !process.env.CI,
    },
    {
      command: `npm run dev -- --hostname 127.0.0.1 --port ${PORT}`,
      url: baseURL,
      env: {
        BACKEND_URL: `http://127.0.0.1:${BACKEND_PORT}`,
        // Its own build directory, so it can run while `make dev` is running.
        NEXT_DIST_DIR: ".next-e2e",
      },
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
  ],
})
