import { ApiError, errorFromResponse, parseJson, postJson } from "@/lib/api"
import {
  tokenResponseSchema,
  type LoginFormValues,
  type Role,
  type SignupFormValues,
  type TokenResponse,
} from "@/lib/schemas/auth"

export async function requestLogin(
  values: LoginFormValues
): Promise<TokenResponse> {
  const response = await postJson("/auth/login", {
    tenant_slug: values.tenantSlug,
    email: values.email,
    password: values.password,
  })
  if (!response.ok) throw await errorFromResponse(response)
  return parseJson(response, tokenResponseSchema)
}

export async function requestSignup(
  values: SignupFormValues
): Promise<TokenResponse> {
  const response = await postJson("/auth/register", {
    tenant_slug: values.tenantSlug,
    email: values.email,
    password: values.password,
  })
  if (!response.ok) throw await errorFromResponse(response)
  return parseJson(response, tokenResponseSchema)
}

/** Returns null when there is no valid session (401); throws on other failures. */
export async function requestRefresh(): Promise<TokenResponse | null> {
  const response = await postJson("/auth/refresh")
  if (response.status === 401) return null
  if (!response.ok) throw await errorFromResponse(response)
  return parseJson(response, tokenResponseSchema)
}

export async function requestLogout(): Promise<void> {
  const response = await postJson("/auth/logout")
  if (!response.ok && response.status !== 401)
    throw await errorFromResponse(response)
}

export const ROLE_HOME: Record<Role, string> = {
  customer: "/account",
  agent: "/agent",
  admin: "/admin",
}

/** Only allow same-origin relative paths, so ?next= cannot redirect off-site. */
export function safeNextPath(next: string | null): string | null {
  if (
    !next ||
    !next.startsWith("/") ||
    next.startsWith("//") ||
    next.includes("\\")
  ) {
    return null
  }
  return next
}

export function isApiError(error: unknown, status?: number): error is ApiError {
  return (
    error instanceof ApiError &&
    (status === undefined || error.status === status)
  )
}
