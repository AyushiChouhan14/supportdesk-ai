"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQuery } from "@tanstack/react-query"
import { LogIn, LogOut, MessageSquarePlus, X } from "lucide-react"
import { useEffect, useState, useSyncExternalStore } from "react"
import { useForm } from "react-hook-form"

import { useAuth } from "@/components/auth/auth-provider"
import { ChatView } from "@/components/chat/chat-thread"
import {
  useCustomerChatClient,
  type ChatClient,
} from "@/components/chat/use-chat-thread"
import { FormField } from "@/components/form-field"
import { ErrorState, LoadingState } from "@/components/state-views"
import { Button } from "@/components/ui/button"
import { isApiError } from "@/lib/auth-api"
import type { User } from "@/lib/schemas/auth"
import { loginFormSchema, type LoginFormValues } from "@/lib/schemas/auth"
import { conversationSchema } from "@/lib/schemas/chat"
import type { WidgetConfig } from "@/lib/schemas/widget"
import { GuestSession, fetchWidgetConfig } from "@/lib/widget-api"

const CLOSE_MESSAGE = { type: "supportdesk:close" } as const

function isFramed() {
  return window.parent !== window
}

const noSubscription = () => () => {}

/** Asks the embed script to close the panel. It checks the message came from this frame. */
function closeWidget() {
  window.parent.postMessage(CLOSE_MESSAGE, "*")
}

export function WidgetApp({ widgetKey }: { widgetKey: string }) {
  const config = useQuery({
    queryKey: ["widget", widgetKey, "config"],
    queryFn: ({ signal }) => fetchWidgetConfig(widgetKey, signal),
    retry: false,
    staleTime: Infinity,
  })
  const { state } = useAuth()
  const framed = useSyncExternalStore(noSubscription, isFramed, () => false)
  const [view, setView] = useState<"chat" | "sign-in">("chat")
  // One guest session for the page's lifetime, kept while the sign-in form is open.
  const [guest] = useState(() => guestClient(widgetKey))

  useEffect(() => {
    if (!isFramed()) return
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !event.defaultPrevented) closeWidget()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  let body: React.ReactNode
  if (config.isPending) {
    body = <LoadingState label="Loading chat…" />
  } else if (config.isError) {
    body = isApiError(config.error, 404) ? (
      <ErrorState
        title="This chat isn't available"
        message="The store's chat widget isn't set up correctly."
      />
    ) : (
      <ErrorState
        title="Couldn't load the chat"
        message={config.error.message}
        onRetry={() => void config.refetch()}
      />
    )
  } else if (state.status === "loading") {
    body = <LoadingState label="Starting chat…" />
  } else {
    const customer = customerOf(state, config.data)
    const signingIn = view === "sign-in"
    body = customer ? (
      <CustomerChat key={customer.id} user={customer} />
    ) : (
      <>
        {signingIn ? (
          <SignInPanel
            store={config.data}
            onDone={() => setView("chat")}
            onCancel={() => setView("chat")}
          />
        ) : null}
        <div hidden={signingIn} className="flex flex-1 flex-col gap-4">
          <GuestChat client={guest} onSignIn={() => setView("sign-in")} />
        </div>
      </>
    )
  }

  return (
    <div className="flex min-h-svh flex-col">
      <header className="sticky top-0 z-10 flex items-center justify-between gap-2 border-b bg-background/95 px-4 py-2 backdrop-blur">
        <div className="flex min-w-0 flex-col">
          <h1 className="truncate font-heading font-medium tracking-tight">
            {config.data ? `${config.data.store_name} support` : "Support"}
          </h1>
          <p className="truncate text-xs text-muted-foreground">
            AI assistant · answers from store policies
          </p>
        </div>
        {framed ? (
          <Button
            variant="ghost"
            size="icon"
            aria-label="Close chat"
            onClick={closeWidget}
          >
            <X aria-hidden />
          </Button>
        ) : null}
      </header>
      <main className="flex flex-1 flex-col gap-4 p-4">{body}</main>
    </div>
  )
}

/**
 * A signed-in customer of this store chats as themselves. Staff, and customers of
 * another store, are treated as guests here.
 */
function customerOf(
  state: ReturnType<typeof useAuth>["state"],
  store: WidgetConfig
): User | null {
  if (state.status !== "authenticated") return null
  const { user } = state
  return user.role === "customer" && user.tenant.slug === store.tenant_slug
    ? user
    : null
}

function ChatToolbar({
  children,
  onNewChat,
  starting,
}: {
  children: React.ReactNode
  onNewChat: () => void
  starting: boolean
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
        {children}
      </div>
      <Button
        variant="outline"
        size="sm"
        disabled={starting}
        onClick={onNewChat}
      >
        <MessageSquarePlus aria-hidden />
        New chat
      </Button>
    </div>
  )
}

type GuestClient = ChatClient & {
  startConversation: GuestSession["startConversation"]
}

function guestClient(widgetKey: string): GuestClient {
  const session = new GuestSession(widgetKey)
  return {
    scope: ["widget", widgetKey, "guest"],
    basePath: "/widget/conversations",
    guest: true,
    request: session.request,
    requestNoContent: session.requestNoContent,
    stream: session.stream,
    startConversation: session.startConversation,
  }
}

function GuestChat({
  client,
  onSignIn,
}: {
  client: GuestClient
  onSignIn: () => void
}) {
  const [round, setRound] = useState(0)
  const conversation = useQuery({
    queryKey: [...client.scope, "current", round],
    queryFn: () => client.startConversation(),
    retry: false,
    staleTime: Infinity,
  })
  const newChat = () => setRound((n) => n + 1)

  return (
    <>
      <ChatToolbar onNewChat={newChat} starting={conversation.isFetching}>
        <span className="truncate">Chatting as a guest</span>
        <Button
          variant="link"
          size="sm"
          className="h-auto p-0"
          onClick={onSignIn}
        >
          <LogIn aria-hidden />
          Sign in for orders
        </Button>
      </ChatToolbar>
      {conversation.isPending ? (
        <LoadingState label="Starting chat…" />
      ) : conversation.isError ? (
        <ErrorState
          title="Couldn't start a chat"
          message={conversation.error.message}
          onRetry={() => void conversation.refetch()}
        />
      ) : (
        <ChatView
          key={conversation.data.id}
          conversationId={conversation.data.id}
          client={client}
          variant="widget"
          onNewChat={newChat}
          onSignIn={onSignIn}
        />
      )}
    </>
  )
}

function CustomerChat({ user }: { user: User }) {
  const client = useCustomerChatClient()
  const { signOut } = useAuth()
  const [round, setRound] = useState(0)
  const conversation = useQuery({
    queryKey: [...client.scope, "widget-current", round],
    queryFn: () =>
      client.request("/conversations", conversationSchema, { method: "POST" }),
    retry: false,
    staleTime: Infinity,
  })
  const leave = useMutation({ mutationFn: signOut })
  const newChat = () => setRound((n) => n + 1)

  return (
    <>
      <ChatToolbar onNewChat={newChat} starting={conversation.isFetching}>
        <span className="truncate">Signed in as {user.email}</span>
        <Button
          variant="link"
          size="sm"
          className="h-auto p-0"
          disabled={leave.isPending}
          onClick={() => leave.mutate()}
        >
          <LogOut aria-hidden />
          Sign out
        </Button>
      </ChatToolbar>
      {conversation.isPending ? (
        <LoadingState label="Starting chat…" />
      ) : conversation.isError ? (
        <ErrorState
          title="Couldn't start a chat"
          message={conversation.error.message}
          onRetry={() => void conversation.refetch()}
        />
      ) : (
        <ChatView
          key={conversation.data.id}
          conversationId={conversation.data.id}
          client={client}
          variant="widget"
          onNewChat={newChat}
        />
      )}
    </>
  )
}

function SignInPanel({
  store,
  onDone,
  onCancel,
}: {
  store: WidgetConfig
  onDone: () => void
  onCancel: () => void
}) {
  const { signIn } = useAuth()
  const [formError, setFormError] = useState<string | null>(null)
  const form = useForm<LoginFormValues>({
    resolver: zodResolver(loginFormSchema),
    defaultValues: { tenantSlug: store.tenant_slug, email: "", password: "" },
  })
  const { errors, isSubmitting } = form.formState

  async function onSubmit(values: LoginFormValues) {
    setFormError(null)
    try {
      // The store comes from the widget key, never from the visitor.
      await signIn({ ...values, tenantSlug: store.tenant_slug }, ["customer"])
      onDone()
    } catch (error) {
      form.resetField("password")
      setFormError(
        isApiError(error, 403)
          ? "Sign in with your customer account to ask about orders."
          : isApiError(error) && [401, 429, 503].includes(error.status)
            ? error.message
            : "Something went wrong. Please try again."
      )
    }
  }

  return (
    <section aria-labelledby="widget-sign-in" className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h2 id="widget-sign-in" className="font-medium">
          Sign in to {store.store_name}
        </h2>
        <p className="text-sm text-muted-foreground">
          Signed-in customers can ask about their orders, returns and exchanges.
          Your guest chat isn&apos;t moved to your account.
        </p>
      </div>
      <form
        noValidate
        onSubmit={form.handleSubmit(onSubmit)}
        className="flex flex-col gap-4"
      >
        <FormField
          id="widget-email"
          label="Email"
          type="email"
          autoComplete="username"
          autoFocus
          registration={form.register("email")}
          error={errors.email}
        />
        <FormField
          id="widget-password"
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
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={isSubmitting}>
            {isSubmitting ? "Signing in…" : "Sign in"}
          </Button>
          <Button type="button" variant="outline" onClick={onCancel}>
            Back to chat
          </Button>
        </div>
      </form>
    </section>
  )
}
