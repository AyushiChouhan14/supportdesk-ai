import { z } from "zod"

export const healthSchema = z.object({
  status: z.literal("ok"),
})

export const readySchema = z.object({
  status: z.enum(["ready", "not_ready"]),
  checks: z.record(z.string(), z.enum(["ok", "error"])),
})

export type Health = z.infer<typeof healthSchema>
export type Ready = z.infer<typeof readySchema>
