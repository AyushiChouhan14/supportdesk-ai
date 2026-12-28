"use client"

import { cn } from "cn"
import { CheckCircle2, Clock, PackageOpen, XCircle } from "lucide-react"
import { useRef, useState } from "react"

import { Button } from "@/components/ui/button"
import { formatDay, formatPaise } from "@/lib/format"
import {
  STATUS_LABEL,
  TYPE_LABEL,
  type MessageAction,
  type Proposal,
} from "@/lib/schemas/actions"

const STATUS_NOTE = {
  pending: "Sent. Our support team will review it and reply here.",
  approved: "Approved by our support team.",
  rejected: "Our support team didn't approve this request.",
} as const

/**
 * A return or exchange the assistant offered. Nothing is requested until the customer
 * presses Confirm; then a person on the support team approves or rejects it.
 */
export function ProposalCard({
  proposal,
  action,
  onConfirm,
}: {
  proposal: Proposal
  action: MessageAction | null
  onConfirm?: () => Promise<void>
}) {
  const [state, setState] = useState<"idle" | "sending">("idle")
  const [problem, setProblem] = useState<string | null>(null)
  // Set synchronously, so a double click can't send twice before the re-render.
  const inFlight = useRef(false)
  const title = `${TYPE_LABEL[proposal.type]} request`

  async function confirm() {
    if (!onConfirm || inFlight.current) return
    inFlight.current = true
    setProblem(null)
    setState("sending")
    try {
      await onConfirm()
    } catch (error) {
      setProblem(
        error instanceof Error ? error.message : "Couldn't send your request."
      )
    } finally {
      inFlight.current = false
      setState("idle")
    }
  }

  return (
    <section
      aria-label={title}
      data-testid="proposal-card"
      data-status={action?.status ?? "proposed"}
      className="flex w-full max-w-[85%] flex-col gap-3 rounded-xl p-4 ring-1 ring-primary/30"
    >
      <h3 className="flex items-center gap-2 text-sm font-medium">
        <PackageOpen className="size-4 text-primary" aria-hidden />
        {title}
      </h3>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted-foreground">Item</dt>
        <dd className="break-words">
          {proposal.product_name} ({proposal.size}, {proposal.colour})
          {proposal.quantity > 1 ? ` × ${proposal.quantity}` : ""}
        </dd>
        <dt className="text-muted-foreground">Order</dt>
        <dd>
          {proposal.order_number}, item {proposal.item_number}
        </dd>
        {proposal.type === "exchange" && proposal.new_size ? (
          <>
            <dt className="text-muted-foreground">New size</dt>
            <dd>
              {proposal.size} → {proposal.new_size}
            </dd>
          </>
        ) : null}
        {proposal.refund_paise !== null ? (
          <>
            <dt className="text-muted-foreground">Refund</dt>
            <dd>
              {formatPaise(proposal.refund_paise)}{" "}
              <span className="text-muted-foreground">(simulated)</span>
            </dd>
          </>
        ) : null}
        {action === null ? (
          <>
            <dt className="text-muted-foreground">Ask by</dt>
            <dd>{formatDay(proposal.last_return_date)}</dd>
          </>
        ) : null}
      </dl>

      {action ? (
        <ActionStatusNote action={action} />
      ) : onConfirm ? (
        <div className="flex flex-col gap-2">
          <p className="text-xs text-muted-foreground">
            Nothing is sent until you confirm. A person on our team then
            approves or rejects it.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              onClick={() => void confirm()}
              disabled={state === "sending"}
              aria-busy={state === "sending"}
            >
              {state === "sending" ? "Sending…" : `Confirm ${proposal.type}`}
            </Button>
            {problem ? (
              <span role="alert" className="text-xs text-destructive">
                {problem}
              </span>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  )
}

function ActionStatusNote({ action }: { action: MessageAction }) {
  const Icon =
    action.status === "approved"
      ? CheckCircle2
      : action.status === "rejected"
        ? XCircle
        : Clock
  return (
    <div role="status" className="flex flex-col gap-1 text-sm">
      <p
        className={cn(
          "flex items-center gap-1.5 font-medium",
          action.status === "approved" && "text-primary",
          action.status === "rejected" && "text-destructive"
        )}
      >
        <Icon className="size-4" aria-hidden />
        {STATUS_LABEL[action.status]}
      </p>
      <p className="text-muted-foreground">{STATUS_NOTE[action.status]}</p>
      {action.decision_note ? (
        <p className="break-words">Reason: {action.decision_note}</p>
      ) : null}
    </div>
  )
}
