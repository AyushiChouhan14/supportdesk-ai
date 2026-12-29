import path from "node:path"
import type { NextConfig } from "next"

const backendUrl = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(
  /\/$/,
  ""
)

/** Sent with every response. The page CSP and framing rules are set in proxy.ts. */
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  {
    key: "Permissions-Policy",
    value: "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
  },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  // Browsers ignore this over plain http, so it is harmless in local runs.
  {
    key: "Strict-Transport-Security",
    value: "max-age=63072000; includeSubDomains",
  },
]

const nextConfig: NextConfig = {
  // The Playwright server uses its own build directory, so it can run next to `make dev`.
  distDir: process.env.NEXT_DIST_DIR ?? ".next",
  // A self-contained server.js for the Docker image (frontend/Dockerfile).
  output: "standalone",
  poweredByHeader: false,
  turbopack: {
    root: path.join(__dirname),
  },
  async headers() {
    // /api responses come from the backend, which sets its own (app/core/middleware.py).
    return [{ source: "/((?!api/).*)", headers: securityHeaders }]
  },
  // Rewrites are fixed at build time, so the image is built with the backend's address.
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${backendUrl}/:path*` }]
  },
}

export default nextConfig
