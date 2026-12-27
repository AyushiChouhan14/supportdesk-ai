import { MessageCircle, Package, ShoppingBag } from "lucide-react"
import Link from "next/link"

import { Greeting } from "@/components/auth/current-user"

const LINKS = [
  {
    href: "/orders",
    title: "My orders",
    description: "Track deliveries and see what you ordered.",
    icon: Package,
  },
  {
    href: "/products",
    title: "Shop",
    description: "Browse the catalogue and check sizes in stock.",
    icon: ShoppingBag,
  },
  {
    href: "/support",
    title: "Support",
    description: "Ask about returns, refunds, shipping and sizes.",
    icon: MessageCircle,
  },
]

export default function AccountPage() {
  return (
    <>
      <Greeting title="My account" />
      <section
        aria-labelledby="orders-support-title"
        className="flex flex-col gap-4"
      >
        <h2
          id="orders-support-title"
          className="font-heading text-lg font-medium"
        >
          Orders and support
        </h2>
        <ul className="grid gap-3 sm:grid-cols-2">
          {LINKS.map(({ href, title, description, icon: Icon }) => (
            <li key={href}>
              <Link
                href={href}
                className="flex h-full items-start gap-3 rounded-xl p-4 ring-1 ring-foreground/10 outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                <Icon className="mt-0.5 size-5 text-primary" aria-hidden />
                <span className="flex flex-col gap-1">
                  <span className="font-medium">{title}</span>
                  <span className="text-sm text-muted-foreground">
                    {description}
                  </span>
                </span>
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </>
  )
}
