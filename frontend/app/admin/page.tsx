import Link from "next/link"

import { Greeting } from "@/components/auth/current-user"
import { EmptyState } from "@/components/state-views"
import { buttonVariants } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"

export default function AdminPage() {
  return (
    <>
      <Greeting title="Overview" />
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Support team</CardTitle>
            <CardDescription>
              Create agent accounts for your support staff.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Link
              href="/admin/agents"
              className={buttonVariants({ variant: "outline" })}
            >
              Manage agents
            </Link>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Knowledge base</CardTitle>
            <CardDescription>
              Upload policies and FAQs the assistant answers from.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Link
              href="/admin/documents"
              className={buttonVariants({ variant: "outline" })}
            >
              Manage documents
            </Link>
          </CardContent>
        </Card>
        <EmptyState
          title="No metrics yet"
          description="Conversation, ticket and refund metrics will appear once customers start chatting."
        />
      </div>
    </>
  )
}
