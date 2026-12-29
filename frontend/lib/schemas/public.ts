import { z } from "zod"

/** Mirrors the server (app/schemas/public.py). */
export const publicConfigSchema = z.object({
  demo_mode: z.boolean(),
  store_signup: z.boolean(),
  customer_signup: z.boolean(),
  demo_accounts: z.array(
    z.object({
      store_name: z.string(),
      store_slug: z.string(),
      email: z.string(),
      role: z.enum(["customer", "agent", "admin"]),
    })
  ),
  demo_password: z.string().nullable(),
})
export type PublicConfig = z.infer<typeof publicConfigSchema>
export type DemoAccount = PublicConfig["demo_accounts"][number]
