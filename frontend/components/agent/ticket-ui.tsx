import { cn } from "cn"
import { useId } from "react"

import { Badge } from "@/components/ui/badge"
import { PRIORITY_LABEL, type TicketPriority } from "@/lib/schemas/tickets"

const PRIORITY_STYLE: Record<TicketPriority, string> = {
  urgent: "bg-destructive/10 text-destructive dark:bg-destructive/20",
  high: "bg-primary text-primary-foreground",
  normal: "bg-secondary text-secondary-foreground",
  low: "border-border bg-transparent text-muted-foreground",
}

export function PriorityBadge({ priority }: { priority: TicketPriority }) {
  return (
    <Badge variant="outline" className={PRIORITY_STYLE[priority]}>
      <span className="sr-only">Priority: </span>
      {PRIORITY_LABEL[priority]}
    </Badge>
  )
}

/** A labelled native select: keyboard and screen reader support come for free. */
export function SelectField({
  label,
  value,
  options,
  onChange,
  disabled = false,
  className,
}: {
  label: string
  value: string
  options: readonly { value: string; label: string }[]
  onChange: (value: string) => void
  disabled?: boolean
  className?: string
}) {
  const id = useId()
  return (
    <div className={cn("flex min-w-0 flex-col gap-1", className)}>
      <label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {label}
      </label>
      <select
        id={id}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
        className="h-9 w-full min-w-0 rounded-lg border border-input bg-background px-2 text-base outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 md:text-sm dark:bg-input/30"
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  )
}
