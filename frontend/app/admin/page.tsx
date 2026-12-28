import { Suspense } from "react"

import { MetricsDashboard } from "@/components/admin/metrics-dashboard"
import { LoadingState } from "@/components/state-views"

export default function AdminPage() {
  return (
    <Suspense fallback={<LoadingState label="Loading metrics…" />}>
      <MetricsDashboard />
    </Suspense>
  )
}
