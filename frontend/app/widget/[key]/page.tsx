import type { Metadata } from "next"

import { WidgetApp } from "@/components/widget/widget-app"

export const metadata: Metadata = {
  title: "Support chat",
  robots: { index: false, follow: false },
}

export default async function WidgetPage({
  params,
}: {
  params: Promise<{ key: string }>
}) {
  const { key } = await params
  return <WidgetApp widgetKey={key} />
}
