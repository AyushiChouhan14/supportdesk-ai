"use client"

import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { cn } from "cn"
import Link from "next/link"
import { usePathname, useRouter, useSearchParams } from "next/navigation"
import { useState } from "react"
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts"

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
import { formatDay, formatPaise } from "@/lib/format"
import {
  MAX_RANGE_DAYS,
  metricsSchema,
  type Metrics,
  type MetricsDay,
} from "@/lib/schemas/metrics"

const PRESETS = [
  { id: "today", label: "Today", days: 1 },
  { id: "7d", label: "7 days", days: 7 },
  { id: "30d", label: "30 days", days: 30 },
  { id: "90d", label: "90 days", days: 90 },
] as const
type PresetId = (typeof PRESETS)[number]["id"]
const DEFAULT_PRESET: PresetId = "30d"
const DAY = /^\d{4}-\d{2}-\d{2}$/

const MANAGE_LINKS = [
  { href: "/admin/agents", label: "Manage agents" },
  { href: "/admin/documents", label: "Manage documents" },
  { href: "/admin/widget", label: "Chat widget" },
]

const PRIMARY = "var(--primary)"
const PRIMARY_SOFT = "color-mix(in oklch, var(--primary) 40%, transparent)"
const AXIS = "var(--muted-foreground)"

/** Today in store time (IST), as YYYY-MM-DD. */
function storeToday(): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(
    new Date()
  )
}

function addDays(day: string, days: number): string {
  const date = new Date(`${day}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() + days)
  return date.toISOString().slice(0, 10)
}

function daysBetween(start: string, end: string): number {
  return (
    Math.round(
      (Date.parse(`${end}T00:00:00Z`) - Date.parse(`${start}T00:00:00Z`)) /
        86_400_000
    ) + 1
  )
}

type Range = { start: string; end: string; preset: PresetId | null }

function rangeFromParams(params: URLSearchParams): Range {
  const start = params.get("start")
  const end = params.get("end")
  if (start && end && DAY.test(start) && DAY.test(end)) {
    return { start, end, preset: null }
  }
  const preset =
    PRESETS.find((p) => p.id === params.get("range")) ??
    PRESETS.find((p) => p.id === DEFAULT_PRESET)!
  const today = storeToday()
  return {
    start: addDays(today, 1 - preset.days),
    end: today,
    preset: preset.id,
  }
}

function shortDay(day: string): string {
  return formatDay(day).replace(/\s\d{4}$/, "")
}

function percent(value: number | null): string {
  return value === null ? "–" : `${Math.round(value * 1000) / 10}%`
}

function duration(ms: number | null): string {
  if (ms === null) return "–"
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`
}

const numbers = new Intl.NumberFormat("en-IN")

export function MetricsDashboard() {
  const user = useCurrentUser()
  const { request } = useAuth()
  const router = useRouter()
  const pathname = usePathname()
  const params = useSearchParams()
  const range = rangeFromParams(new URLSearchParams(params.toString()))

  const metrics = useQuery({
    queryKey: [
      "tenant",
      user.tenant.id,
      "admin",
      "metrics",
      range.start,
      range.end,
    ],
    queryFn: () =>
      request(
        `/admin/metrics?${new URLSearchParams({ start: range.start, end: range.end })}`,
        metricsSchema
      ),
    retry: false,
    placeholderData: keepPreviousData,
  })

  function go(next: Record<string, string>) {
    router.replace(`${pathname}?${new URLSearchParams(next)}`, {
      scroll: false,
    })
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-3 md:flex-row md:items-end md:justify-between">
        <div className="flex flex-col gap-1">
          <h1 className="font-heading text-2xl font-medium tracking-tight">
            Overview
          </h1>
          <p className="text-muted-foreground">
            How the assistant is doing at {user.tenant.name}. Days are in India
            time.
          </p>
        </div>
        <nav aria-label="Manage" className="flex flex-wrap gap-2">
          {MANAGE_LINKS.map((link) => (
            <Link
              key={link.href}
              href={link.href}
              className={buttonVariants({ variant: "outline", size: "sm" })}
            >
              {link.label}
            </Link>
          ))}
        </nav>
      </div>

      <RangePicker
        key={`${range.start}:${range.end}`}
        range={range}
        onPreset={(id) => go({ range: id })}
        onCustom={(start, end) => go({ start, end })}
      />

      {metrics.isPending ? (
        <LoadingState label="Loading metrics…" />
      ) : metrics.isError ? (
        <ErrorState
          title="Couldn't load metrics"
          message={metrics.error.message}
          onRetry={() => void metrics.refetch()}
        />
      ) : (
        <div
          className={cn(
            "flex flex-col gap-6 transition-opacity",
            metrics.isPlaceholderData && "opacity-60"
          )}
          aria-busy={metrics.isPlaceholderData}
        >
          <MetricsBody metrics={metrics.data} />
        </div>
      )}
    </div>
  )
}

function RangePicker({
  range,
  onPreset,
  onCustom,
}: {
  range: Range
  onPreset: (id: PresetId) => void
  onCustom: (start: string, end: string) => void
}) {
  const [start, setStart] = useState(range.start)
  const [end, setEnd] = useState(range.end)
  const today = storeToday()
  const problem =
    !DAY.test(start) || !DAY.test(end)
      ? "Choose both dates."
      : start > end
        ? "The start date must be on or before the end date."
        : daysBetween(start, end) > MAX_RANGE_DAYS
          ? `Choose a range of at most ${MAX_RANGE_DAYS} days.`
          : null

  return (
    <section
      aria-label="Date range"
      className="flex flex-col gap-4 rounded-xl p-4 ring-1 ring-foreground/10 md:flex-row md:items-end md:justify-between"
    >
      <div
        className="flex flex-wrap gap-2"
        role="group"
        aria-label="Quick ranges"
      >
        {PRESETS.map((preset) => (
          <Button
            key={preset.id}
            variant={range.preset === preset.id ? "default" : "outline"}
            size="sm"
            aria-pressed={range.preset === preset.id}
            onClick={() => onPreset(preset.id)}
          >
            {preset.label}
          </Button>
        ))}
      </div>
      <form
        className="flex flex-col gap-2"
        onSubmit={(event) => {
          event.preventDefault()
          if (!problem) onCustom(start, end)
        }}
      >
        <div className="flex flex-wrap items-end gap-2">
          <div className="flex flex-col gap-1">
            <Label htmlFor="metrics-start">From</Label>
            <Input
              id="metrics-start"
              type="date"
              value={start}
              max={today}
              onChange={(event) => setStart(event.target.value)}
              className="h-9 w-40"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="metrics-end">To</Label>
            <Input
              id="metrics-end"
              type="date"
              value={end}
              max={today}
              onChange={(event) => setEnd(event.target.value)}
              className="h-9 w-40"
            />
          </div>
          <Button
            type="submit"
            variant="outline"
            size="sm"
            className="h-9"
            disabled={problem !== null}
          >
            Apply
          </Button>
        </div>
        {problem && (start !== range.start || end !== range.end) ? (
          <p role="alert" className="text-sm text-destructive">
            {problem}
          </p>
        ) : null}
      </form>
    </section>
  )
}

function MetricsBody({ metrics }: { metrics: Metrics }) {
  const quiet =
    metrics.questions.total === 0 &&
    metrics.tokens.total === 0 &&
    metrics.feedback.up + metrics.feedback.down === 0
  const period =
    metrics.start === metrics.end
      ? formatDay(metrics.start)
      : `${formatDay(metrics.start)} – ${formatDay(metrics.end)}`

  return (
    <>
      <p className="text-sm text-muted-foreground" aria-live="polite">
        Showing {period}.
      </p>
      {quiet ? (
        <EmptyState
          title="No activity in this range"
          description="Numbers appear here once customers start asking questions. Try a longer range."
        />
      ) : null}

      <section
        aria-label="Summary"
        className="grid grid-cols-2 gap-4 lg:grid-cols-4"
      >
        <Stat
          label="Questions"
          value={numbers.format(metrics.questions.total)}
          detail={`${numbers.format(metrics.questions.guest)} from widget guests`}
        />
        <Stat
          label="Escalation rate"
          value={percent(metrics.escalation.rate)}
          detail={`${metrics.escalation.escalated} of ${metrics.escalation.conversations} conversations got a ticket`}
        />
        <Stat
          label="Reply time p50 / p95"
          value={`${duration(metrics.latency.p50_ms)} / ${duration(metrics.latency.p95_ms)}`}
          detail={`First word p50 ${duration(metrics.latency.first_token_p50_ms)} · ${metrics.latency.replies} replies`}
        />
        <Stat
          label="Satisfaction"
          value={percent(metrics.feedback.satisfaction)}
          detail={`${metrics.feedback.up} helpful · ${metrics.feedback.down} not helpful`}
        />
        <Stat
          label="Tokens"
          value={numbers.format(metrics.tokens.total)}
          detail={`${numbers.format(metrics.tokens.prompt)} in · ${numbers.format(metrics.tokens.completion)} out`}
        />
        <Stat
          label="Estimated cost"
          value={
            metrics.cost.estimated_paise === null
              ? "–"
              : formatPaise(metrics.cost.estimated_paise)
          }
          detail={
            metrics.cost.estimated_paise === null
              ? "Set LLM prices to see an estimate"
              : "From the configured prices per million tokens"
          }
        />
        <Stat
          label="Refunds approved"
          value={formatPaise(metrics.requests.refunds_paise)}
          detail="Simulated; no money moves"
        />
        <BudgetCard
          title="AI budget today"
          label="Store token budget used today"
          daily={metrics.llm_budget.daily_tokens}
          used={metrics.llm_budget.used_today}
        />
        <BudgetCard
          title="Guest budget today"
          label="Guest token budget used today"
          daily={metrics.guest_budget.daily_tokens}
          used={metrics.guest_budget.used_today}
        />
      </section>

      <div className="grid gap-4 lg:grid-cols-2">
        <ChartCard
          title="Questions per day"
          description="Signed-in customers and widget guests."
          summary={`${metrics.questions.signed_in} questions from signed-in customers and ${metrics.questions.guest} from guests.`}
        >
          <BarChart data={metrics.daily} margin={{ left: -16, right: 8 }}>
            <CartesianGrid vertical={false} stroke="var(--border)" />
            <XAxis
              dataKey="date"
              tickFormatter={shortDay}
              stroke={AXIS}
              fontSize={12}
            />
            <YAxis allowDecimals={false} stroke={AXIS} fontSize={12} />
            <Tooltip
              content={<DayTooltip />}
              cursor={{ fill: "var(--muted)" }}
            />
            <Legend wrapperStyle={{ fontSize: 12 }} />
            <Bar
              dataKey={(day: MetricsDay) => day.questions - day.guest_questions}
              name="Signed in"
              stackId="q"
              fill={PRIMARY}
            />
            <Bar
              dataKey="guest_questions"
              name="Guests"
              stackId="q"
              fill={PRIMARY_SOFT}
              radius={[4, 4, 0, 0]}
            />
          </BarChart>
        </ChartCard>

        <ChartCard
          title="Reply time"
          description="Whole reply, p50 and p95, in milliseconds."
          summary={`Median reply time ${duration(metrics.latency.p50_ms)}, 95th percentile ${duration(metrics.latency.p95_ms)}.`}
        >
          <LineChart data={metrics.daily} margin={{ left: -8, right: 8 }}>
            <CartesianGrid vertical={false} stroke="var(--border)" />
            <XAxis
              dataKey="date"
              tickFormatter={shortDay}
              stroke={AXIS}
              fontSize={12}
            />
            <YAxis stroke={AXIS} fontSize={12} />
            <Tooltip content={<DayTooltip unit=" ms" />} />
            <Legend wrapperStyle={{ fontSize: 12 }} />
            <Line
              type="monotone"
              dataKey="p50_ms"
              name="p50"
              stroke={PRIMARY}
              strokeWidth={2}
              dot={false}
              connectNulls
            />
            <Line
              type="monotone"
              dataKey="p95_ms"
              name="p95"
              stroke={PRIMARY_SOFT}
              strokeWidth={2}
              strokeDasharray="4 4"
              dot={false}
              connectNulls
            />
          </LineChart>
        </ChartCard>

        <ChartCard
          title="Tokens per day"
          description="Chat replies and ticket suggestions."
          summary={`${numbers.format(metrics.tokens.total)} tokens in this range.`}
        >
          <BarChart data={metrics.daily} margin={{ left: 0, right: 8 }}>
            <CartesianGrid vertical={false} stroke="var(--border)" />
            <XAxis
              dataKey="date"
              tickFormatter={shortDay}
              stroke={AXIS}
              fontSize={12}
            />
            <YAxis stroke={AXIS} fontSize={12} />
            <Tooltip
              content={<DayTooltip />}
              cursor={{ fill: "var(--muted)" }}
            />
            <Bar
              dataKey="tokens"
              name="Tokens"
              fill={PRIMARY}
              radius={[4, 4, 0, 0]}
            />
          </BarChart>
        </ChartCard>

        <ChartCard
          title="Tickets per day"
          description="Conversations passed to the support team."
          summary={`${metrics.daily.reduce((sum, day) => sum + day.escalations, 0)} tickets opened in this range.`}
        >
          <LineChart data={metrics.daily} margin={{ left: -16, right: 8 }}>
            <CartesianGrid vertical={false} stroke="var(--border)" />
            <XAxis
              dataKey="date"
              tickFormatter={shortDay}
              stroke={AXIS}
              fontSize={12}
            />
            <YAxis allowDecimals={false} stroke={AXIS} fontSize={12} />
            <Tooltip content={<DayTooltip />} />
            <Line
              type="monotone"
              dataKey="escalations"
              name="Tickets"
              stroke={PRIMARY}
              strokeWidth={2}
              dot={false}
            />
          </LineChart>
        </ChartCard>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <ReplyBreakdown replies={metrics.replies} />
        <RequestOutcomes requests={metrics.requests} />
      </div>

      <DailyTable days={metrics.daily} />
    </>
  )
}

function Stat({
  label,
  value,
  detail,
}: {
  label: string
  value: string
  detail: string
}) {
  return (
    <Card size="sm">
      <CardHeader>
        <CardDescription>{label}</CardDescription>
        <CardTitle className="text-xl tabular-nums">{value}</CardTitle>
      </CardHeader>
      <CardContent className="text-xs text-muted-foreground">
        {detail}
      </CardContent>
    </Card>
  )
}

function BudgetCard({
  title,
  label,
  daily,
  used,
}: {
  title: string
  label: string
  /** null: no limit is set. 0: turned off. */
  daily: number | null
  used: number
}) {
  const share = daily === null ? 0 : daily === 0 ? 1 : Math.min(used / daily, 1)
  return (
    <Card size="sm">
      <CardHeader>
        <CardDescription>{title}</CardDescription>
        <CardTitle className="text-xl tabular-nums">
          {daily === null ? "No limit" : daily === 0 ? "Off" : percent(share)}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-2 text-xs text-muted-foreground">
        {daily !== null && (
          <div
            role="progressbar"
            aria-label={label}
            aria-valuemin={0}
            aria-valuemax={daily}
            aria-valuenow={Math.min(used, daily)}
            className="h-2 overflow-hidden rounded-full bg-muted"
          >
            <div
              className="h-full rounded-full bg-primary"
              style={{ width: `${share * 100}%` }}
            />
          </div>
        )}
        {daily === null
          ? `${numbers.format(used)} tokens used today`
          : `${numbers.format(used)} of ${numbers.format(daily)} tokens`}
      </CardContent>
    </Card>
  )
}

function ChartCard({
  title,
  description,
  summary,
  children,
}: {
  title: string
  description: string
  summary: string
  children: React.ReactElement
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>
        <figure className="flex flex-col gap-2">
          <div
            role="img"
            aria-label={`${title}. ${summary}`}
            className="h-56 w-full"
          >
            <ResponsiveContainer width="100%" height="100%">
              {children}
            </ResponsiveContainer>
          </div>
          <figcaption className="sr-only">
            {summary} The table below lists every day.
          </figcaption>
        </figure>
      </CardContent>
    </Card>
  )
}

type TooltipProps = {
  active?: boolean
  label?: string | number
  payload?: { name?: string | number; value?: number | string | null }[]
  unit?: string
}

function DayTooltip({ active, label, payload, unit = "" }: TooltipProps) {
  if (!active || !payload?.length || typeof label !== "string") return null
  return (
    <div className="rounded-lg bg-popover px-3 py-2 text-xs text-popover-foreground shadow-md ring-1 ring-foreground/10">
      <p className="font-medium">{formatDay(label)}</p>
      {payload.map((item) => (
        <p key={String(item.name)}>
          {item.name}:{" "}
          {item.value === null || item.value === undefined
            ? "–"
            : `${numbers.format(Number(item.value))}${unit}`}
        </p>
      ))}
    </div>
  )
}

const REPLY_LABELS: [keyof Metrics["replies"], string][] = [
  ["documents", "Answered from documents"],
  ["order_tools", "Answered from order data"],
  ["small_talk", "Greetings and small talk"],
  ["not_found", "Not found in documents"],
  ["sign_in", "Guests asked to sign in"],
  ["needs_person", "Offered a person instead of acting"],
  ["stopped", "Stopped by the customer"],
  ["failed", "Failed"],
]

function ReplyBreakdown({ replies }: { replies: Metrics["replies"] }) {
  const total = Object.values(replies).reduce((sum, n) => sum + n, 0)
  return (
    <Card>
      <CardHeader>
        <CardTitle>How replies went</CardTitle>
        <CardDescription>
          {numbers.format(total)} assistant replies.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="flex flex-col gap-3">
          {REPLY_LABELS.map(([key, label]) => {
            const value = replies[key]
            const share = total === 0 ? 0 : value / total
            return (
              <li key={key} className="flex flex-col gap-1">
                <div className="flex justify-between gap-2">
                  <span>{label}</span>
                  <span className="text-muted-foreground tabular-nums">
                    {numbers.format(value)} ·{" "}
                    {percent(total === 0 ? null : share)}
                  </span>
                </div>
                <div
                  aria-hidden
                  className="h-1.5 overflow-hidden rounded-full bg-muted"
                >
                  <div
                    className="h-full rounded-full bg-primary"
                    style={{ width: `${share * 100}%` }}
                  />
                </div>
              </li>
            )
          })}
        </ul>
      </CardContent>
    </Card>
  )
}

function RequestOutcomes({ requests }: { requests: Metrics["requests"] }) {
  const rows = [
    { label: "Returns", counts: requests.returns },
    { label: "Exchanges", counts: requests.exchanges },
  ]
  return (
    <Card>
      <CardHeader>
        <CardTitle>Return and exchange requests</CardTitle>
        <CardDescription>
          Requests made in this range, by where they are now.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <table className="w-full text-sm">
          <caption className="sr-only">Request outcomes</caption>
          <thead>
            <tr className="text-left text-muted-foreground">
              <th scope="col" className="py-1 font-normal">
                Type
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                Pending
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                Approved
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                Rejected
              </th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.map(({ label, counts }) => (
              <tr key={label} className="border-t">
                <th scope="row" className="py-2 text-left font-medium">
                  {label}
                </th>
                <td className="py-2 text-right">{counts.pending}</td>
                <td className="py-2 text-right">{counts.approved}</td>
                <td className="py-2 text-right">{counts.rejected}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  )
}

function DailyTable({ days }: { days: MetricsDay[] }) {
  return (
    <details className="rounded-xl ring-1 ring-foreground/10">
      <summary className="cursor-pointer rounded-xl px-4 py-3 text-sm font-medium outline-none focus-visible:ring-3 focus-visible:ring-ring/50">
        Daily numbers as a table
      </summary>
      <div className="overflow-x-auto px-4 pb-4">
        <table className="w-full min-w-[36rem] text-sm">
          <caption className="sr-only">Metrics per day</caption>
          <thead>
            <tr className="text-left text-muted-foreground">
              <th scope="col" className="py-1 font-normal">
                Day
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                Questions
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                From guests
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                Tickets
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                Tokens
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                p50
              </th>
              <th scope="col" className="py-1 text-right font-normal">
                p95
              </th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {days.map((day) => (
              <tr key={day.date} className="border-t">
                <th scope="row" className="py-1.5 text-left font-normal">
                  {formatDay(day.date)}
                </th>
                <td className="py-1.5 text-right">{day.questions}</td>
                <td className="py-1.5 text-right">{day.guest_questions}</td>
                <td className="py-1.5 text-right">{day.escalations}</td>
                <td className="py-1.5 text-right">
                  {numbers.format(day.tokens)}
                </td>
                <td className="py-1.5 text-right">{duration(day.p50_ms)}</td>
                <td className="py-1.5 text-right">{duration(day.p95_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}
