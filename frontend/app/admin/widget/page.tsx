import { WidgetSettingsManager } from "@/components/admin/widget-settings"

export default function AdminWidgetPage() {
  return (
    <>
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-2xl font-medium tracking-tight">
          Chat widget
        </h1>
        <p className="text-muted-foreground">
          Put the assistant on your own website.
        </p>
      </div>
      <WidgetSettingsManager />
    </>
  )
}
