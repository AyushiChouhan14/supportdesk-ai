import { cn } from "cn"
import { Check, X } from "lucide-react"

import { formatDateTime, ORDER_STATUS_LABEL } from "@/lib/format"
import type { OrderStatus, TimelineStep } from "@/lib/schemas/store"

export function OrderTimeline({
  status,
  steps,
}: {
  status: OrderStatus
  steps: TimelineStep[]
}) {
  return (
    <ol className="flex flex-col" aria-label="Order progress">
      {steps.map((step, index) => {
        const current = step.status === status
        const cancelled = step.status === "cancelled"
        const nextReached = steps[index + 1]?.reached ?? false
        return (
          <li
            key={step.status}
            aria-current={current ? "step" : undefined}
            className="relative flex gap-3 pb-6 last:pb-0"
          >
            {index < steps.length - 1 ? (
              <span
                aria-hidden
                className={cn(
                  "absolute top-7 bottom-1 left-3 w-0.5 -translate-x-1/2 rounded-full",
                  nextReached ? "bg-primary" : "bg-border"
                )}
              />
            ) : null}
            <span
              aria-hidden
              className={cn(
                "relative flex size-6 shrink-0 items-center justify-center rounded-full border-2",
                !step.reached && "border-border bg-background",
                step.reached &&
                  !cancelled &&
                  "border-primary bg-primary text-primary-foreground",
                cancelled &&
                  "border-destructive bg-destructive text-background",
                current && "ring-4 ring-primary/20"
              )}
            >
              {cancelled ? (
                <X className="size-3.5" strokeWidth={3} />
              ) : step.reached ? (
                <Check className="size-3.5" strokeWidth={3} />
              ) : null}
            </span>
            <div className="flex min-w-0 flex-col">
              <span
                className={cn(
                  step.reached ? "font-medium" : "text-muted-foreground"
                )}
              >
                {ORDER_STATUS_LABEL[step.status]}
                <span className="sr-only">
                  {step.reached ? ", done" : ", not yet"}
                </span>
              </span>
              {step.at ? (
                <time
                  dateTime={step.at}
                  className="text-sm text-muted-foreground"
                >
                  {formatDateTime(step.at)}
                </time>
              ) : (
                <span className="text-sm text-muted-foreground">
                  {step.reached ? "Time not recorded" : "Pending"}
                </span>
              )}
            </div>
          </li>
        )
      })}
    </ol>
  )
}
