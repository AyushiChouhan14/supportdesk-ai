"use client"

import { useQuery } from "@tanstack/react-query"

import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { apiGet } from "@/lib/api"
import { healthSchema, readySchema } from "@/lib/schemas/health"

function StatusRow({
  label,
  value,
  ok,
}: {
  label: string
  value: string
  ok: boolean
}) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-muted-foreground">{label}</span>
      <Badge variant={ok ? "default" : "destructive"}>{value}</Badge>
    </div>
  )
}

export function ApiStatus() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: ({ signal }) => apiGet("/health", healthSchema, { signal }),
    retry: false,
  })
  const ready = useQuery({
    queryKey: ["ready"],
    queryFn: ({ signal }) =>
      apiGet("/ready", readySchema, { signal, acceptStatuses: [503] }),
    retry: false,
  })

  const isLoading = health.isPending || ready.isPending
  const isError = health.isError || ready.isError

  function retry() {
    void health.refetch()
    void ready.refetch()
  }

  return (
    <Card role="region" aria-labelledby="api-status-title">
      <CardHeader>
        <CardTitle id="api-status-title">API status</CardTitle>
        <CardDescription>
          Requests go through /api to the FastAPI backend.
        </CardDescription>
      </CardHeader>
      <CardContent
        aria-live="polite"
        aria-busy={isLoading}
        className="flex flex-col gap-2"
      >
        {isLoading ? (
          <p className="text-muted-foreground">Checking the API…</p>
        ) : isError ? (
          <div role="alert" className="flex flex-col items-start gap-2">
            <p className="font-medium text-destructive">
              Could not reach the API.
            </p>
            <p className="text-muted-foreground">
              Start the backend with <code>make dev</code>, then try again.
            </p>
            <Button variant="outline" onClick={retry}>
              Retry
            </Button>
          </div>
        ) : (
          <>
            <StatusRow label="GET /health" value={health.data.status} ok />
            <StatusRow
              label="GET /ready"
              value={ready.data.status}
              ok={ready.data.status === "ready"}
            />
            {Object.entries(ready.data.checks).map(([name, value]) => (
              <StatusRow
                key={name}
                label={name.charAt(0).toUpperCase() + name.slice(1)}
                value={value}
                ok={value === "ok"}
              />
            ))}
          </>
        )}
      </CardContent>
    </Card>
  )
}
