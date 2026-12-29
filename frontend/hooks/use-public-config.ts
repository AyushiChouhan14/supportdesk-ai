"use client"

import { useQuery } from "@tanstack/react-query"
import { useSyncExternalStore } from "react"

import { apiGet } from "@/lib/api"
import { publicConfigSchema } from "@/lib/schemas/public"

const subscribe = () => () => {}

/** Demo mode and sign-up switches. Until it loads (or if it fails) nothing demo-specific
 * shows; the server refuses what demo mode turns off either way.
 * Data stays hidden until after hydration so the first client render matches the
 * server HTML, which never includes this config. A sibling can fill the cache
 * before a Suspense child hydrates, so the query also waits until then. */
export function usePublicConfig() {
  const hydrated = useSyncExternalStore(
    subscribe,
    () => true,
    () => false
  )
  const query = useQuery({
    queryKey: ["public-config"],
    queryFn: ({ signal }) =>
      apiGet("/public-config", publicConfigSchema, { signal }),
    staleTime: 5 * 60_000,
    retry: 1,
    enabled: hydrated,
  })
  return hydrated ? query : { ...query, data: undefined }
}
