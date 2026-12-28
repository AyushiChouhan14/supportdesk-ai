// A stand-in backend for the Playwright Next.js server. Browser requests are mocked in
// each test with page.route; this only answers what the Next.js server itself fetches:
// the widget config that proxy.ts turns into a frame-ancestors header.
import { createServer } from "node:http"

export const WIDGET_KEYS = {
  "shop-widget-key-0001": {
    store_name: "Drapeo",
    tenant_slug: "drapeo",
    allowed_origins: ["http://shop.example"],
  },
  "closed-widget-key-0002": {
    store_name: "Drapeo",
    tenant_slug: "drapeo",
    allowed_origins: [],
  },
}

const port = Number(process.env.MOCK_BACKEND_PORT ?? 3101)

createServer((request, response) => {
  const url = new URL(request.url ?? "/", `http://127.0.0.1:${port}`)
  const send = (status, body) => {
    response.writeHead(status, { "Content-Type": "application/json" })
    response.end(JSON.stringify(body))
  }
  if (url.pathname === "/health") return send(200, { status: "ok" })
  const config = /^\/widget\/config\/([A-Za-z0-9_-]+)$/.exec(url.pathname)
  if (config) {
    const store = WIDGET_KEYS[config[1]]
    return store
      ? send(200, store)
      : send(404, { detail: "This chat widget isn't available" })
  }
  return send(404, { detail: "Not mocked" })
}).listen(port, "127.0.0.1")
