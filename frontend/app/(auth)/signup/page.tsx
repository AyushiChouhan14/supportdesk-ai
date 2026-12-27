import type { Metadata } from "next"
import { Suspense } from "react"

import { SignupForm } from "@/components/auth/signup-form"
import { LoadingState } from "@/components/state-views"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "@/components/ui/card"

export const metadata: Metadata = { title: "Create account · SupportDesk AI" }

export default function SignupPage() {
  return (
    <Card>
      <CardHeader>
        <h1 className="font-heading text-xl font-medium">
          Create your account
        </h1>
        <CardDescription>
          Track orders and get help from the store. Staff accounts are created
          by an admin.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Suspense fallback={<LoadingState label="Loading sign-up form…" />}>
          <SignupForm />
        </Suspense>
      </CardContent>
    </Card>
  )
}
