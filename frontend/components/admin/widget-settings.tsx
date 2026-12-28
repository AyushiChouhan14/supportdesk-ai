"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Check, Copy, ExternalLink, Plus, Trash2 } from "lucide-react"
import { useState } from "react"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { Button, buttonVariants } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { isApiError } from "@/lib/auth-api"
import { widgetSettingsSchema, type WidgetSettings } from "@/lib/schemas/widget"

/** Pydantic prefixes validator messages; the rest is written for admins. */
function cleanMessage(message: string) {
  return message.replace(/^Value error, /, "")
}

export function WidgetSettingsManager() {
  const user = useCurrentUser()
  const { request } = useAuth()
  const queryKey = ["tenant", user.tenant.id, "admin", "widget"]
  const settings = useQuery({
    queryKey,
    queryFn: () => request("/admin/widget", widgetSettingsSchema),
    retry: false,
  })

  if (settings.isPending)
    return <LoadingState label="Loading widget settings…" />
  if (settings.isError) {
    return (
      <ErrorState
        title="Couldn't load widget settings"
        message={settings.error.message}
        onRetry={() => void settings.refetch()}
      />
    )
  }
  return (
    <div className="grid items-start gap-4 lg:grid-cols-2">
      <EmbedCard settings={settings.data} />
      <OriginsCard settings={settings.data} queryKey={queryKey} />
    </div>
  )
}

function EmbedCard({ settings }: { settings: WidgetSettings }) {
  const snippet = `<script src="${window.location.origin}/widget.js" data-widget-key="${settings.widget_key}" async></script>`
  return (
    <Card role="region" aria-labelledby="embed-title">
      <CardHeader>
        <CardTitle id="embed-title">Add the chat to your site</CardTitle>
        <CardDescription>
          Paste this before the closing &lt;/body&gt; tag. The key is public: it
          only names your store. Guests get policy answers; order questions need
          a sign-in.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="flex flex-col gap-2">
          <Label htmlFor="widget-key">Public widget key</Label>
          <div className="flex gap-2">
            <Input
              id="widget-key"
              readOnly
              value={settings.widget_key}
              className="h-9 font-mono text-xs"
            />
            <CopyButton text={settings.widget_key} label="Copy key" />
          </div>
        </div>
        <div className="flex flex-col gap-2">
          <span id="snippet-label" className="text-sm font-medium">
            Embed code
          </span>
          <pre
            aria-labelledby="snippet-label"
            tabIndex={0}
            className="overflow-x-auto rounded-lg bg-muted p-3 text-xs outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
          >
            <code>{snippet}</code>
          </pre>
          <div className="flex flex-wrap gap-2">
            <CopyButton text={snippet} label="Copy embed code" />
            <a
              href={`/widget/${encodeURIComponent(settings.widget_key)}`}
              target="_blank"
              rel="noopener noreferrer"
              className={buttonVariants({ variant: "outline", size: "sm" })}
            >
              <ExternalLink aria-hidden />
              Open the widget page
            </a>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle")
  return (
    <span className="flex items-center gap-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="h-9"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(text)
            setState("copied")
          } catch {
            setState("failed")
          }
        }}
      >
        {state === "copied" ? <Check aria-hidden /> : <Copy aria-hidden />}
        {label}
      </Button>
      <span role="status" className="text-xs text-muted-foreground">
        {state === "copied"
          ? "Copied"
          : state === "failed"
            ? "Couldn't copy; select the text instead."
            : ""}
      </span>
    </span>
  )
}

function OriginsCard({
  settings,
  queryKey,
}: {
  settings: WidgetSettings
  queryKey: string[]
}) {
  const { request } = useAuth()
  const queryClient = useQueryClient()
  const [origins, setOrigins] = useState(settings.allowed_origins)
  const [draft, setDraft] = useState("")
  const [saved, setSaved] = useState(false)
  const full = origins.length >= settings.max_origins
  const changed = origins.join(" ") !== settings.allowed_origins.join(" ")

  const save = useMutation({
    mutationFn: (next: string[]) =>
      request("/admin/widget", widgetSettingsSchema, {
        method: "PUT",
        body: JSON.stringify({ allowed_origins: next }),
      }),
    onSuccess: (updated) => {
      // The server's list is normalized (lower case, no default port, no duplicates).
      setOrigins(updated.allowed_origins)
      setSaved(true)
      queryClient.setQueryData(queryKey, updated)
    },
  })

  function add() {
    const value = draft.trim()
    if (!value || full) return
    setSaved(false)
    if (!origins.includes(value)) setOrigins([...origins, value])
    setDraft("")
  }

  return (
    <Card role="region" aria-labelledby="origins-title">
      <CardHeader>
        <CardTitle id="origins-title">Allowed sites</CardTitle>
        <CardDescription>
          The chat only opens on these origins (scheme, host and port, no path).
          Everywhere else the browser refuses to show it.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            add()
          }}
        >
          <Label htmlFor="new-origin">Add an origin</Label>
          <div className="flex gap-2">
            <Input
              id="new-origin"
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              placeholder="https://shop.example.com"
              autoCapitalize="none"
              spellCheck={false}
              aria-describedby="new-origin-hint"
              className="h-9"
            />
            <Button
              type="submit"
              variant="outline"
              className="h-9"
              disabled={full || !draft.trim()}
            >
              <Plus aria-hidden />
              Add
            </Button>
          </div>
          <p id="new-origin-hint" className="text-xs text-muted-foreground">
            Up to {settings.max_origins}. Saved only when you press Save.
          </p>
        </form>

        {origins.length === 0 ? (
          <EmptyState
            title="No sites allowed yet"
            description="Until you add one, the chat can't be embedded anywhere."
          />
        ) : (
          <ul
            className="flex flex-col divide-y rounded-lg ring-1 ring-foreground/10"
            aria-label="Allowed origins"
          >
            {origins.map((origin) => (
              <li
                key={origin}
                className="flex items-center justify-between gap-2 px-3 py-2"
              >
                <span className="truncate font-mono text-xs">{origin}</span>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Remove ${origin}`}
                  onClick={() => {
                    setSaved(false)
                    setOrigins(origins.filter((o) => o !== origin))
                  }}
                >
                  <Trash2 aria-hidden />
                </Button>
              </li>
            ))}
          </ul>
        )}

        {save.isError ? (
          <p
            role="alert"
            className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive"
          >
            {isApiError(save.error, 422)
              ? cleanMessage(save.error.message)
              : isApiError(save.error, 403)
                ? "Only admins can change widget settings."
                : "Couldn't save. Please try again."}
          </p>
        ) : null}
        {saved && !changed ? (
          <p role="status" className="text-sm text-muted-foreground">
            Saved. New pages load with these sites allowed.
          </p>
        ) : null}
        <div className="flex gap-2">
          <Button
            disabled={!changed || save.isPending}
            onClick={() => save.mutate(origins)}
          >
            {save.isPending ? "Saving…" : "Save"}
          </Button>
          <Button
            variant="outline"
            disabled={!changed || save.isPending}
            onClick={() => {
              save.reset()
              setOrigins(settings.allowed_origins)
            }}
          >
            Undo changes
          </Button>
        </div>
      </CardContent>
    </Card>
  )
}
