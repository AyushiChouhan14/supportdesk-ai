"use client"

import { SendHorizontal, Square } from "lucide-react"
import { useEffect, useId, useImperativeHandle, useRef, useState } from "react"

import { Button } from "@/components/ui/button"
import { cleanMessage, MAX_MESSAGE_CHARS } from "@/lib/schemas/chat"

const COUNTER_FROM = MAX_MESSAGE_CHARS - 200

export type ComposerHandle = {
  /** Puts text in the box (e.g. a suggested question) and focuses it. */
  fill: (text: string) => void
}

export function Composer({
  ref,
  busy,
  onSend,
  onStop,
}: {
  ref?: React.Ref<ComposerHandle>
  busy: boolean
  onSend: (content: string) => Promise<boolean>
  onStop: () => void
}) {
  const [value, setValue] = useState("")
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const labelId = useId()
  const hintId = useId()
  const trimmed = cleanMessage(value)
  const tooLong = value.length > MAX_MESSAGE_CHARS

  useImperativeHandle(ref, () => ({
    fill: (text) => {
      setValue(text)
      textareaRef.current?.focus()
    },
  }))

  // Grow with the text, up to about six lines.
  useEffect(() => {
    const textarea = textareaRef.current
    if (!textarea) return
    textarea.style.height = "auto"
    textarea.style.height = `${Math.min(textarea.scrollHeight, 160)}px`
  }, [value])

  async function submit() {
    if (busy || !trimmed || tooLong) return
    setValue("")
    const accepted = await onSend(trimmed)
    // Refused before streaming (rate limit, busy): give the text back.
    if (!accepted) setValue((current) => current || trimmed)
    textareaRef.current?.focus()
  }

  return (
    <form
      className="sticky bottom-0 -mx-4 flex flex-col gap-1 border-t bg-background/95 px-4 pt-3 pb-4 backdrop-blur sm:-mx-6 sm:px-6"
      onSubmit={(event) => {
        event.preventDefault()
        void submit()
      }}
    >
      <label id={labelId} className="sr-only" htmlFor={`${labelId}-input`}>
        Your message
      </label>
      <div className="flex items-end gap-2">
        <textarea
          ref={textareaRef}
          id={`${labelId}-input`}
          rows={1}
          value={value}
          placeholder="Type your question…"
          aria-describedby={hintId}
          aria-invalid={tooLong || undefined}
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault()
              void submit()
            }
            if (event.key === "Escape" && busy) {
              event.preventDefault()
              onStop()
            }
          }}
          className="min-h-10 w-full min-w-0 resize-none rounded-lg border border-input bg-transparent px-3 py-2 text-base outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 aria-invalid:border-destructive md:text-sm dark:bg-input/30"
        />
        {busy ? (
          <Button
            type="button"
            variant="outline"
            className="size-10 shrink-0"
            aria-label="Stop reply"
            onClick={onStop}
          >
            <Square aria-hidden className="fill-current" />
          </Button>
        ) : (
          <Button
            type="submit"
            className="size-10 shrink-0"
            aria-label="Send"
            disabled={!trimmed || tooLong}
          >
            <SendHorizontal aria-hidden />
          </Button>
        )}
      </div>
      <p
        id={hintId}
        className="flex justify-between gap-2 text-xs text-muted-foreground"
      >
        <span>
          {busy
            ? "Replying… Press Esc to stop."
            : "Enter to send, Shift+Enter for a new line."}
        </span>
        {value.length > COUNTER_FROM ? (
          <span className={tooLong ? "text-destructive" : undefined}>
            {value.length}/{MAX_MESSAGE_CHARS}
          </span>
        ) : null}
      </p>
    </form>
  )
}
