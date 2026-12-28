import { NextResponse, type NextRequest } from "next/server"

const backendUrl = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(
  /\/$/,
  ""
)

/** /widget/<public widget key>, the page the embed script opens in an iframe. */
const WIDGET_PAGE = /^\/widget\/([A-Za-z0-9_-]{16,64})\/?$/
/** Same rule as the backend (app/core/widget.py), checked again before it goes in a header. */
const ORIGIN =
  /^https?:\/\/[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*(:\d{1,5})?$/
const CONFIG_TIMEOUT_MS = 3000

/** The store's allowed origins, or 'none' when the key is unknown or the backend fails. */
async function widgetFrameAncestors(widgetKey: string): Promise<string> {
  try {
    const response = await fetch(`${backendUrl}/widget/config/${widgetKey}`, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: AbortSignal.timeout(CONFIG_TIMEOUT_MS),
    })
    if (!response.ok) return "'none'"
    const body: unknown = await response.json()
    const listed =
      typeof body === "object" && body !== null && "allowed_origins" in body
        ? body.allowed_origins
        : null
    const origins = Array.isArray(listed)
      ? listed.filter(
          (origin): origin is string =>
            typeof origin === "string" && ORIGIN.test(origin)
        )
      : []
    return origins.length > 0 ? origins.join(" ") : "'none'"
  } catch {
    return "'none'"
  }
}

/**
 * Only the widget page may be framed, and only by the store's allowed origins. Every
 * other page refuses to be framed at all.
 */
export async function proxy(request: NextRequest) {
  const widget = WIDGET_PAGE.exec(request.nextUrl.pathname)
  const ancestors = widget ? await widgetFrameAncestors(widget[1]) : "'none'"
  const response = NextResponse.next()
  response.headers.set(
    "Content-Security-Policy",
    `frame-ancestors ${ancestors}`
  )
  if (!widget) response.headers.set("X-Frame-Options", "DENY")
  return response
}

export const config = {
  matcher: ["/((?!api/|_next/static|_next/image|favicon\\.ico|widget\\.js).*)"],
}
