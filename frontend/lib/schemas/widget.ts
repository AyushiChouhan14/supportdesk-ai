import { z } from "zod"

/** Mirrors the server's pattern (app/schemas/widget.py). */
export const WIDGET_KEY_PATTERN = /^[A-Za-z0-9_-]{16,64}$/

export const widgetConfigSchema = z.object({
  store_name: z.string(),
  tenant_slug: z.string(),
  allowed_origins: z.array(z.string()),
})
export type WidgetConfig = z.infer<typeof widgetConfigSchema>

export const guestSessionSchema = z.object({
  token: z.string(),
  expires_in: z.number().int().positive(),
  store_name: z.string(),
  tenant_slug: z.string(),
})

export const widgetSettingsSchema = z.object({
  widget_key: z.string(),
  allowed_origins: z.array(z.string()),
  max_origins: z.number().int().positive(),
})
export type WidgetSettings = z.infer<typeof widgetSettingsSchema>
