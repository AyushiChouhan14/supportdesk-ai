"use client"

import { useQueryClient } from "@tanstack/react-query"
import {
  createContext,
  use,
  useEffect,
  useState,
  useSyncExternalStore,
} from "react"

import { SessionManager, type AuthState } from "@/lib/session-manager"

const AuthContext = createContext<SessionManager | null>(null)
const SERVER_STATE: AuthState = { status: "loading" }

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient()
  const [manager] = useState(() => new SessionManager())

  useEffect(
    () => manager.start(() => queryClient.clear()),
    [manager, queryClient]
  )

  return <AuthContext value={manager}>{children}</AuthContext>
}

export function useAuth() {
  const manager = use(AuthContext)
  if (!manager) throw new Error("useAuth must be used inside <AuthProvider>")
  const state = useSyncExternalStore(
    manager.subscribe,
    manager.getState,
    () => SERVER_STATE
  )
  return {
    state,
    signIn: manager.signIn,
    signUp: manager.signUp,
    signOut: manager.signOut,
    retry: manager.restore,
    request: manager.request,
    requestNoContent: manager.requestNoContent,
    stream: manager.stream,
  }
}
