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
 * Scripts run only with this request's nonce ('strict-dynamic' lets Next's own chunks
 * load). Styles allow 'unsafe-inline' because server-rendered style attributes (charts,
 * popovers) cannot carry a nonce.
 */
function contentSecurityPolicy(nonce: string, frameAncestors: string) {
  const dev = process.env.NODE_ENV === "development"
  return [
    "default-src 'self'",
    // React needs eval in development only, for server error stacks.
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' blob: data:",
    "font-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    `frame-ancestors ${frameAncestors}`,
  ].join("; ")
}

/**
 * Sets the page's CSP with a fresh nonce, which Next.js reads from the request header and
 * adds to its scripts. Only the widget page may be framed, and only by the store's allowed
 * origins; every other page refuses to be framed at all.
 */
export async function proxy(request: NextRequest) {
  const widget = WIDGET_PAGE.exec(request.nextUrl.pathname)
  const ancestors = widget ? await widgetFrameAncestors(widget[1]) : "'none'"
  const nonce = Buffer.from(crypto.randomUUID()).toString("base64")
  const policy = contentSecurityPolicy(nonce, ancestors)

  const requestHeaders = new Headers(request.headers)
  requestHeaders.set("x-nonce", nonce)
  requestHeaders.set("Content-Security-Policy", policy)
  const response = NextResponse.next({ request: { headers: requestHeaders } })
  response.headers.set("Content-Security-Policy", policy)
  if (!widget) response.headers.set("X-Frame-Options", "DENY")
  return response
}

export const config = {
  matcher: ["/((?!api/|_next/static|_next/image|favicon\\.ico|widget\\.js).*)"],
}
