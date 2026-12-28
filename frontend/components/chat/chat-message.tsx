"use client"

import { cn } from "cn"
import {
  AlertCircle,
  ChevronDown,
  FileText,
  LogIn,
  RotateCcw,
  ThumbsDown,
  ThumbsUp,
  UserRound,
} from "lucide-react"
import { useId, useRef, useState } from "react"

import { ProposalCard } from "@/components/chat/proposal-card"
import { Button } from "@/components/ui/button"
import { formatDateTime } from "@/lib/format"
import {
  splitCitations,
  type ChatMessage,
  type Rating,
  type Source,
} from "@/lib/schemas/chat"

export function CustomerMessage({
  content,
  sending = false,
}: {
  content: string
  sending?: boolean
}) {
  return (
    <li
      className="flex flex-col items-end gap-1"
      data-testid="customer-message"
    >
      <span className="sr-only">You said:</span>
      <p className="max-w-[85%] rounded-2xl rounded-br-md bg-primary px-4 py-2 break-words whitespace-pre-wrap text-primary-foreground">
        {content}
      </p>
      {sending ? (
        <span className="text-xs text-muted-foreground">Sending…</span>
      ) : null}
    </li>
  )
}

/** A reply written by a person on the support team. Their identity isn't shown. */
export function AgentMessage({
  content,
  createdAt,
}: {
  content: string
  createdAt: string
}) {
  return (
    <li className="flex flex-col items-start gap-1" data-testid="agent-message">
      <span className="flex items-center gap-1 text-xs font-medium text-primary">
        <UserRound className="size-3.5" aria-hidden />
        Support team
        <span className="sr-only"> said:</span>
      </span>
      <p className="max-w-[85%] rounded-2xl rounded-bl-md bg-primary/10 px-4 py-2 break-words whitespace-pre-wrap ring-1 ring-primary/20">
        {content}
      </p>
      <time dateTime={createdAt} className="text-xs text-muted-foreground">
        {formatDateTime(createdAt)}
      </time>
    </li>
  )
}

type ReplyActions = {
  /** Shown on the latest reply when it was stopped or failed. */
  onRetry?: () => void
  /** Shown when the assistant couldn't answer and no one has been asked yet. */
  onRequestPerson?: () => Promise<void>
  onRate?: (rating: Rating | null) => Promise<void>
  /** Sends the return or exchange proposed on this reply. */
  onConfirm?: () => Promise<void>
  /** Widget guests: opens sign-in after an order question. */
  onSignIn?: () => void
}

export function AssistantMessage({
  message,
  streaming = false,
  thinking = false,
  actions = {},
}: {
  message: Pick<
    ChatMessage,
    "id" | "content" | "status" | "evidence" | "sources" | "rating"
  > &
    Partial<Pick<ChatMessage, "proposal" | "action">>
  streaming?: boolean
  thinking?: boolean
  actions?: ReplyActions
}) {
  const [sourcesOpen, setSourcesOpen] = useState(false)
  const sourcesId = useId()
  const sourceRefs = useRef(new Map<number, HTMLLIElement>())
  const byNumber = new Map(message.sources.map((s) => [s.number, s]))

  function showSource(number: number) {
    setSourcesOpen(true)
    // After the list renders, move focus to the source so it's read out and visible.
    requestAnimationFrame(() => {
      const item = sourceRefs.current.get(number)
      item?.focus()
      item?.scrollIntoView({ block: "nearest" })
    })
  }

  return (
    <li
      className="flex flex-col items-start gap-2"
      data-testid="assistant-message"
      data-status={streaming ? "streaming" : message.status}
    >
      <span className="sr-only">Assistant said:</span>
      <div
        className={cn(
          "max-w-[85%] rounded-2xl rounded-bl-md bg-muted px-4 py-2 break-words whitespace-pre-wrap",
          message.status === "failed" && "border border-destructive/40"
        )}
      >
        {thinking ? (
          <span className="text-muted-foreground">Checking our policies…</span>
        ) : (
          <ReplyText
            text={message.content}
            sources={byNumber}
            onCite={showSource}
          />
        )}
        {streaming && !thinking ? (
          <span
            aria-hidden
            className="ml-0.5 inline-block h-4 w-1.5 translate-y-0.5 animate-pulse rounded-sm bg-primary/60 motion-reduce:animate-none"
          />
        ) : null}
      </div>

      {!streaming ? <ReplyStatus message={message} /> : null}

      {!streaming && message.proposal ? (
        <ProposalCard
          proposal={message.proposal}
          action={message.action ?? null}
          onConfirm={actions.onConfirm}
        />
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        {message.sources.length > 0 ? (
          <Button
            variant="ghost"
            size="sm"
            aria-expanded={sourcesOpen}
            aria-controls={sourcesId}
            onClick={() => setSourcesOpen((open) => !open)}
          >
            <FileText aria-hidden />
            {message.sources.length === 1
              ? "1 source"
              : `${message.sources.length} sources`}
            <ChevronDown
              aria-hidden
              className={cn(
                "transition-transform",
                sourcesOpen && "rotate-180"
              )}
            />
          </Button>
        ) : null}
        {!streaming && actions.onRate ? (
          <Feedback rating={message.rating} onRate={actions.onRate} />
        ) : null}
        {!streaming && actions.onRetry ? (
          <Button variant="outline" size="sm" onClick={actions.onRetry}>
            <RotateCcw aria-hidden />
            Retry
          </Button>
        ) : null}
        {!streaming && actions.onRequestPerson ? (
          <RequestPerson onRequest={actions.onRequestPerson} />
        ) : null}
        {!streaming && actions.onSignIn ? (
          <Button size="sm" onClick={actions.onSignIn}>
            <LogIn aria-hidden />
            Sign in
          </Button>
        ) : null}
      </div>

      {message.sources.length > 0 ? (
        <ol
          id={sourcesId}
          hidden={!sourcesOpen}
          aria-label="Sources"
          className="flex w-full max-w-[85%] flex-col gap-2"
        >
          {message.sources.map((source) => (
            <li
              key={source.chunk_id}
              ref={(node) => {
                if (node) sourceRefs.current.set(source.number, node)
                else sourceRefs.current.delete(source.number)
              }}
              tabIndex={-1}
              className="rounded-xl p-3 text-sm ring-1 ring-foreground/10 outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
              data-testid="source"
            >
              <p className="font-medium">
                <span className="text-primary">[{source.number}]</span>{" "}
                {sourceLabel(source)}
                {source.page ? (
                  <span className="text-muted-foreground">
                    {" "}
                    · page {source.page}
                  </span>
                ) : null}
                {!source.cited ? (
                  <span className="text-muted-foreground"> · related</span>
                ) : null}
              </p>
              <p className="mt-1 whitespace-pre-wrap text-muted-foreground">
                {source.excerpt}
              </p>
            </li>
          ))}
        </ol>
      ) : null}
    </li>
  )
}

export function sourceLabel(source: Source) {
  return (source.heading ?? source.title).split(" > ").join(" › ")
}

/** Plain text with [n] markers turned into buttons that open the matching source. */
function ReplyText({
  text,
  sources,
  onCite,
}: {
  text: string
  sources: Map<number, Source>
  onCite: (number: number) => void
}) {
  return (
    <>
      {splitCitations(text).map((part, index) => {
        if (part.kind === "text") return <span key={index}>{part.text}</span>
        const source = sources.get(part.number)
        // An invented or not-yet-known number stays plain text.
        if (!source) return <span key={index}>[{part.number}]</span>
        return (
          <button
            key={index}
            type="button"
            onClick={() => onCite(part.number)}
            aria-label={`Source ${part.number}: ${sourceLabel(source)}`}
            className="mx-0.5 inline-flex h-5 min-w-5 -translate-y-0.5 items-center justify-center rounded-md bg-primary/10 px-1 text-xs font-medium text-primary outline-none hover:bg-primary/20 focus-visible:ring-3 focus-visible:ring-ring/50"
          >
            {part.number}
          </button>
        )
      })}
    </>
  )
}

function ReplyStatus({ message }: { message: Pick<ChatMessage, "status"> }) {
  if (message.status === "stopped") {
    return <span className="text-xs text-muted-foreground">Stopped</span>
  }
  if (message.status === "failed") {
    return (
      <span className="flex items-center gap-1 text-xs text-destructive">
        <AlertCircle className="size-3.5" aria-hidden />
        This reply didn&apos;t finish.
      </span>
    )
  }
  return null
}

function Feedback({
  rating,
  onRate,
}: {
  rating: Rating | null
  onRate: (rating: Rating | null) => Promise<void>
}) {
  const [problem, setProblem] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  async function choose(value: Rating) {
    setProblem(null)
    setSaving(true)
    try {
      // Pressing the selected thumb again clears it.
      await onRate(rating === value ? null : value)
    } catch (error) {
      setProblem(error instanceof Error ? error.message : "Couldn't save.")
    } finally {
      setSaving(false)
    }
  }

  return (
    <span className="flex items-center gap-1">
      <Button
        variant="ghost"
        size="icon"
        aria-label="Helpful"
        aria-pressed={rating === "up"}
        disabled={saving}
        onClick={() => void choose("up")}
        className="aria-pressed:bg-primary/10 aria-pressed:text-primary"
      >
        <ThumbsUp aria-hidden />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        aria-label="Not helpful"
        aria-pressed={rating === "down"}
        disabled={saving}
        onClick={() => void choose("down")}
        className="aria-pressed:bg-primary/10 aria-pressed:text-primary"
      >
        <ThumbsDown aria-hidden />
      </Button>
      {problem ? (
        <span role="alert" className="text-xs text-destructive">
          {problem}
        </span>
      ) : null}
    </span>
  )
}

function RequestPerson({ onRequest }: { onRequest: () => Promise<void> }) {
  const [state, setState] = useState<"idle" | "saving" | "error">("idle")
  return (
    <span className="flex flex-wrap items-center gap-2">
      <Button
        variant="outline"
        size="sm"
        disabled={state === "saving"}
        onClick={async () => {
          setState("saving")
          try {
            await onRequest()
            setState("idle")
          } catch {
            setState("error")
          }
        }}
      >
        <UserRound aria-hidden />
        {state === "saving" ? "Asking…" : "Talk to a person"}
      </Button>
      {state === "error" ? (
        <span role="alert" className="text-xs text-destructive">
          Couldn&apos;t reach the team. Please try again.
        </span>
      ) : null}
    </span>
  )
}
