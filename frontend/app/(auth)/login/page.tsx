import type { Metadata } from "next"
import { Suspense } from "react"

import { LoginForm } from "@/components/auth/login-form"
import { LoadingState } from "@/components/state-views"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "@/components/ui/card"

export const metadata: Metadata = { title: "Sign in · SupportDesk AI" }

export default function LoginPage() {
  return (
    <Card>
      <CardHeader>
        <h1 className="font-heading text-xl font-medium">Sign in</h1>
        <CardDescription>
          Customers, support agents and admins all sign in here.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Suspense fallback={<LoadingState label="Loading sign-in form…" />}>
          <LoginForm />
        </Suspense>
      </CardContent>
    </Card>
  )
}
