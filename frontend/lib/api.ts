import type { z } from "zod"

import { errorBodySchema } from "@/lib/schemas/auth"

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = "ApiError"
    this.status = status
  }
}

type ApiGetOptions = {
  /** Non-2xx statuses whose body is still a valid, schema-checked payload. */
  acceptStatuses?: number[]
  signal?: AbortSignal
}

export async function parseJson<T>(
  response: Response,
  schema: z.ZodType<T>
): Promise<T> {
  let body: unknown
  try {
    body = await response.json()
  } catch {
    throw new ApiError("Response was not valid JSON", response.status)
  }

  const parsed = schema.safeParse(body)
  if (!parsed.success) {
    throw new ApiError(
      "Response did not match the expected shape",
      response.status
    )
  }
  return parsed.data
}

/** Turns a failed response into an ApiError carrying a message safe to show users. */
export async function errorFromResponse(response: Response): Promise<ApiError> {
  let message = `Request failed with status ${response.status}`
  try {
    const parsed = errorBodySchema.safeParse(await response.json())
    if (parsed.success) {
      const { detail } = parsed.data
      message =
        typeof detail === "string" ? detail : (detail[0]?.msg ?? message)
    }
  } catch {
    // Keep the generic message for non-JSON bodies.
  }
  // Only a vague "try again later" is made specific; other limits explain themselves.
  const vague = /try again later\.$/i
  if (response.status === 429 && vague.test(message)) {
    const retryAfter = Number(response.headers.get("Retry-After"))
    if (Number.isFinite(retryAfter) && retryAfter > 0) {
      const wait = `try again in ${Math.ceil(retryAfter / 60)} min.`
      message = message.replace(vague, (match) =>
        match[0] === "T" ? wait.replace("t", "T") : wait
      )
    }
  }
  return new ApiError(message, response.status)
}

export async function apiGet<T>(
  path: string,
  schema: z.ZodType<T>,
  { acceptStatuses = [], signal }: ApiGetOptions = {}
): Promise<T> {
  const response = await fetch(`/api${path}`, {
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal,
  })

  if (!response.ok && !acceptStatuses.includes(response.status)) {
    throw new ApiError(
      `Request failed with status ${response.status}`,
      response.status
    )
  }
  return parseJson(response, schema)
}

export async function postJson(
  path: string,
  body?: unknown,
  headers?: HeadersInit
) {
  return fetch(`/api${path}`, {
    method: "POST",
    headers: {
      Accept: "application/json",
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      ...headers,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
    cache: "no-store",
  })
}
