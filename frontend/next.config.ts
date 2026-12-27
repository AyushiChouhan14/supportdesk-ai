import path from "node:path"
import type { NextConfig } from "next"

const backendUrl = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(/\/$/, "")

const nextConfig: NextConfig = {
  turbopack: {
    root: path.join(__dirname),
  },
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${backendUrl}/:path*` }]
  },
}

export default nextConfig
