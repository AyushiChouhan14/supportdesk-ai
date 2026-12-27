"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useForm } from "react-hook-form"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { FormField } from "@/components/form-field"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { isApiError } from "@/lib/auth-api"
import {
  agentListSchema,
  agentSchema,
  createAgentFormSchema,
  type CreateAgentFormValues,
} from "@/lib/schemas/auth"

export function AgentsManager() {
  const user = useCurrentUser()
  const { request } = useAuth()
  const queryClient = useQueryClient()
  const queryKey = ["tenant", user.tenant.id, "admin", "agents"]

  const agents = useQuery({
    queryKey,
    queryFn: () => request("/admin/agents", agentListSchema),
    retry: false,
  })

  const [formError, setFormError] = useState<string | null>(null)
  const [created, setCreated] = useState<string | null>(null)
  const form = useForm<CreateAgentFormValues>({
    resolver: zodResolver(createAgentFormSchema),
    defaultValues: { email: "", password: "" },
  })
  const { errors } = form.formState

  const createAgent = useMutation({
    mutationFn: (values: CreateAgentFormValues) =>
      request("/admin/agents", agentSchema, {
        method: "POST",
        body: JSON.stringify(values),
      }),
    onSuccess: async (agent) => {
      form.reset()
      setCreated(agent.email)
      await queryClient.invalidateQueries({ queryKey })
    },
    onError: (error) => {
      if (isApiError(error, 409)) {
        form.setError("email", {
          message: "An account with this email already exists.",
        })
      } else if (isApiError(error, 403)) {
        setFormError("Only admins can add agents.")
      } else {
        setFormError("We couldn't add the agent. Please try again.")
      }
    },
  })

  function onSubmit(values: CreateAgentFormValues) {
    setFormError(null)
    setCreated(null)
    createAgent.mutate(values)
  }

  return (
    <div className="grid items-start gap-4 md:grid-cols-[1fr_minmax(0,22rem)]">
      <Card role="region" aria-labelledby="agent-list-title">
        <CardHeader>
          <CardTitle id="agent-list-title">Current agents</CardTitle>
        </CardHeader>
        <CardContent aria-busy={agents.isPending}>
          {agents.isPending ? (
            <LoadingState label="Loading agents…" />
          ) : agents.isError ? (
            <ErrorState
              title="Couldn't load agents"
              message={agents.error.message}
              onRetry={() => void agents.refetch()}
            />
          ) : agents.data.length === 0 ? (
            <EmptyState
              title="No agents yet"
              description="Add your first agent so customers can reach a person."
            />
          ) : (
            <ul className="flex flex-col divide-y">
              {agents.data.map((agent) => (
                <li
                  key={agent.id}
                  className="flex items-center justify-between gap-2 py-2"
                >
                  <span className="truncate">{agent.email}</span>
                  <span className="text-sm text-muted-foreground">Agent</span>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card role="region" aria-labelledby="add-agent-title">
        <CardHeader>
          <CardTitle id="add-agent-title">Add an agent</CardTitle>
          <CardDescription>
            Share the password with them securely.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form
            noValidate
            onSubmit={form.handleSubmit(onSubmit)}
            className="flex flex-col gap-4"
          >
            <FormField
              id="agent-email"
              label="Email"
              type="email"
              autoComplete="off"
              registration={form.register("email")}
              error={errors.email}
            />
            <FormField
              id="agent-password"
              label="Temporary password"
              type="password"
              autoComplete="new-password"
              hint="At least 12 characters."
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
            {created ? (
              <p
                role="status"
                className="rounded-lg bg-primary/10 px-3 py-2 text-sm text-primary"
              >
                Added {created}.
              </p>
            ) : null}
            <Button
              type="submit"
              className="h-10"
              disabled={createAgent.isPending}
            >
              {createAgent.isPending ? "Adding…" : "Add agent"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}
