"use client"

import { Button } from "@/components/ui/button"
import type { DemoAccount } from "@/lib/schemas/public"

const ROLE_LABEL: Record<DemoAccount["role"], string> = {
  customer: "Customer",
  agent: "Agent",
  admin: "Admin",
}

/** The shared demo logins. Picking one fills the form; the visitor still presses Sign in. */
export function DemoAccounts({
  accounts,
  password,
  onPick,
}: {
  accounts: DemoAccount[]
  password: string | null
  onPick: (account: DemoAccount) => void
}) {
  const stores = [...new Set(accounts.map((account) => account.store_name))]
  return (
    <section
      aria-labelledby="demo-accounts-heading"
      className="flex flex-col gap-3 rounded-lg border bg-muted/40 p-3"
    >
      <div className="flex flex-col gap-1">
        <h2 id="demo-accounts-heading" className="text-sm font-medium">
          Demo accounts
        </h2>
        <p className="text-xs text-muted-foreground">
          {password ? (
            <>
              Pick one to fill the form. The password for all of them is{" "}
              <code className="rounded bg-background px-1 font-mono">
                {password}
              </code>
              .
            </>
          ) : (
            "Pick one to fill the form."
          )}
        </p>
      </div>
      {stores.map((store) => (
        <div key={store} className="flex flex-col gap-2">
          <p className="text-xs font-medium text-muted-foreground">{store}</p>
          <div className="flex flex-wrap gap-2">
            {accounts
              .filter((account) => account.store_name === store)
              .map((account) => (
                <Button
                  key={account.email}
                  type="button"
                  variant="outline"
                  size="sm"
                  aria-label={`Use the ${store} ${account.role} account`}
                  onClick={() => onPick(account)}
                >
                  {ROLE_LABEL[account.role]}
                </Button>
              ))}
          </div>
        </div>
      ))}
    </section>
  )
}
