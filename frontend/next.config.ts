import path from "node:path"
import type { NextConfig } from "next"

const backendUrl = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(
  /\/$/,
  ""
)

const nextConfig: NextConfig = {
  // The Playwright server uses its own build directory, so it can run next to `make dev`.
  distDir: process.env.NEXT_DIST_DIR ?? ".next",
  turbopack: {
    root: path.join(__dirname),
  },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${backendUrl}/:path*` }]
  },
}

export default nextConfig
