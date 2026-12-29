"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import Link from "next/link"
import { useRouter, useSearchParams } from "next/navigation"
import { useEffect, useState } from "react"
import { useForm } from "react-hook-form"

import { useAuth } from "@/components/auth/auth-provider"
import { DemoAccounts } from "@/components/auth/demo-accounts"
import { FormField } from "@/components/form-field"
import { Button } from "@/components/ui/button"
import { usePublicConfig } from "@/hooks/use-public-config"
import { ROLE_HOME, isApiError, safeNextPath } from "@/lib/auth-api"
import { loginFormSchema, type LoginFormValues } from "@/lib/schemas/auth"

export function LoginForm() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const next = safeNextPath(searchParams.get("next"))
  const { state, signIn } = useAuth()
  const [formError, setFormError] = useState<string | null>(null)
  const config = usePublicConfig()

  const form = useForm<LoginFormValues>({
    resolver: zodResolver(loginFormSchema),
    defaultValues: {
      tenantSlug: searchParams.get("store") ?? "",
      email: "",
      password: "",
    },
  })
  const { errors, isSubmitting } = form.formState

  useEffect(() => {
    if (state.status === "authenticated")
      router.replace(next ?? ROLE_HOME[state.user.role])
  }, [state, next, router])

  async function onSubmit(values: LoginFormValues) {
    setFormError(null)
    try {
      await signIn(values)
    } catch (error) {
      form.resetField("password")
      setFormError(
        isApiError(error) && [401, 429, 503].includes(error.status)
          ? error.message
          : "Something went wrong. Please try again."
      )
    }
  }

  const store = searchParams.get("store")
  const signupHref = store
    ? `/signup?store=${encodeURIComponent(store)}`
    : "/signup"

  return (
    <form
      noValidate
      onSubmit={form.handleSubmit(onSubmit)}
      className="flex flex-col gap-4"
    >
      {config.data?.demo_mode && config.data.demo_accounts.length > 0 ? (
        <DemoAccounts
          accounts={config.data.demo_accounts}
          password={config.data.demo_password}
          onPick={(account) => {
            const fill = { shouldValidate: true, shouldDirty: true }
            form.setValue("tenantSlug", account.store_slug, fill)
            form.setValue("email", account.email, fill)
            if (config.data?.demo_password)
              form.setValue("password", config.data.demo_password, fill)
            form.setFocus("password")
          }}
        />
      ) : null}
      <FormField
        id="tenantSlug"
        label="Store ID"
        hint="The short name of the store, for example drapeo."
        autoComplete="organization"
        autoCapitalize="none"
        spellCheck={false}
        registration={form.register("tenantSlug")}
        error={errors.tenantSlug}
      />
      <FormField
        id="email"
        label="Email"
        type="email"
        autoComplete="username"
        registration={form.register("email")}
        error={errors.email}
      />
      <FormField
        id="password"
        label="Password"
        type="password"
        autoComplete="current-password"
        registration={form.register("password")}
        error={errors.password}
      />
      {formError ? (
        <p
          role="alert"
          className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive"
        >
          {formError}
        </p>
      ) : null}
      <Button type="submit" size="lg" className="h-10" disabled={isSubmitting}>
        {isSubmitting ? "Signing in…" : "Sign in"}
      </Button>
      {config.data?.customer_signup === false ? null : (
        <p className="text-center text-sm text-muted-foreground">
          New customer?{" "}
          <Link
            href={signupHref}
            className="font-medium text-primary underline-offset-4 hover:underline"
          >
            Create an account
          </Link>
        </p>
      )}
    </form>
  )
}
