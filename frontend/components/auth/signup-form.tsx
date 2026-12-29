"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import Link from "next/link"
import { useRouter, useSearchParams } from "next/navigation"
import { useEffect, useState } from "react"
import { useForm } from "react-hook-form"

import { useAuth } from "@/components/auth/auth-provider"
import { FormField } from "@/components/form-field"
import { Button } from "@/components/ui/button"
import { usePublicConfig } from "@/hooks/use-public-config"
import { ROLE_HOME, isApiError } from "@/lib/auth-api"
import { signupFormSchema, type SignupFormValues } from "@/lib/schemas/auth"

export function SignupForm() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const { state, signUp } = useAuth()
  const [formError, setFormError] = useState<string | null>(null)
  const config = usePublicConfig()

  const form = useForm<SignupFormValues>({
    resolver: zodResolver(signupFormSchema),
    defaultValues: {
      tenantSlug: searchParams.get("store") ?? "",
      email: "",
      password: "",
      confirmPassword: "",
    },
  })
  const { errors, isSubmitting } = form.formState

  useEffect(() => {
    if (state.status === "authenticated")
      router.replace(ROLE_HOME[state.user.role])
  }, [state, router])

  async function onSubmit(values: SignupFormValues) {
    setFormError(null)
    try {
      await signUp(values)
    } catch (error) {
      if (isApiError(error, 409)) {
        form.setError("email", {
          message: "An account with this email already exists.",
        })
      } else if (isApiError(error, 404)) {
        form.setError("tenantSlug", { message: "We couldn't find that store." })
      } else if (isApiError(error, 422) || isApiError(error, 403)) {
        setFormError(error.message)
      } else {
        setFormError("Something went wrong. Please try again.")
      }
    }
  }

  if (config.data?.customer_signup === false) {
    return (
      <div className="flex flex-col gap-4 text-sm">
        <p role="status">
          This is a demo, so new accounts are turned off. Sign in with one of
          the demo accounts instead.
        </p>
        <Link
          href="/login"
          className="font-medium text-primary underline-offset-4 hover:underline"
        >
          Go to sign in
        </Link>
      </div>
    )
  }

  return (
    <form
      noValidate
      onSubmit={form.handleSubmit(onSubmit)}
      className="flex flex-col gap-4"
    >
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
        autoComplete="email"
        registration={form.register("email")}
        error={errors.email}
      />
      <FormField
        id="password"
        label="Password"
        type="password"
        autoComplete="new-password"
        hint="At least 12 characters."
        registration={form.register("password")}
        error={errors.password}
      />
      <FormField
        id="confirmPassword"
        label="Confirm password"
        type="password"
        autoComplete="new-password"
        registration={form.register("confirmPassword")}
        error={errors.confirmPassword}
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
        {isSubmitting ? "Creating account…" : "Create account"}
      </Button>
      <p className="text-center text-sm text-muted-foreground">
        Already have an account?{" "}
        <Link
          href="/login"
          className="font-medium text-primary underline-offset-4 hover:underline"
        >
          Sign in
        </Link>
      </p>
    </form>
  )
}
