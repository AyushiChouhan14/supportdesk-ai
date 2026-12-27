import { z } from "zod"

export const roleSchema = z.enum(["customer", "agent", "admin"])
export type Role = z.infer<typeof roleSchema>

export const userSchema = z.object({
  id: z.string(),
  email: z.string(),
  role: roleSchema,
  tenant: z.object({ id: z.string(), name: z.string(), slug: z.string() }),
})
export type User = z.infer<typeof userSchema>

export const tokenResponseSchema = z.object({
  access_token: z.string().min(1),
  token_type: z.literal("bearer"),
  expires_in: z.number().int().positive(),
  user: userSchema,
})
export type TokenResponse = z.infer<typeof tokenResponseSchema>

export const agentSchema = z.object({
  id: z.string(),
  email: z.string(),
  role: z.literal("agent"),
})
export const agentListSchema = z.array(agentSchema)
export type Agent = z.infer<typeof agentSchema>

export const errorBodySchema = z.object({
  detail: z.union([z.string(), z.array(z.object({ msg: z.string() }))]),
})

const storeField = z
  .string()
  .trim()
  .toLowerCase()
  .min(1, "Enter your store ID")
  .regex(
    /^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$/,
    "Use lowercase letters, numbers and dashes"
  )

const newPassword = z
  .string()
  .min(12, "Use at least 12 characters")
  .max(128, "Use at most 128 characters")

export const loginFormSchema = z.object({
  tenantSlug: storeField,
  email: z.string().trim().min(1, "Enter your email"),
  password: z.string().min(1, "Enter your password"),
})
export type LoginFormValues = z.infer<typeof loginFormSchema>

export const signupFormSchema = z
  .object({
    tenantSlug: storeField,
    email: z.email("Enter a valid email"),
    password: newPassword,
    confirmPassword: z.string(),
  })
  .refine((values) => values.password === values.confirmPassword, {
    message: "Passwords do not match",
    path: ["confirmPassword"],
  })
export type SignupFormValues = z.infer<typeof signupFormSchema>

export const createAgentFormSchema = z.object({
  email: z.email("Enter a valid email"),
  password: newPassword,
})
export type CreateAgentFormValues = z.infer<typeof createAgentFormSchema>
