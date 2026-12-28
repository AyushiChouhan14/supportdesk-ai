import { RequestQueue } from "@/components/agent/request-queue"
import { Greeting } from "@/components/auth/current-user"
import { parseRequestFilters } from "@/lib/schemas/actions"

type SearchParams = Promise<Record<string, string | string[] | undefined>>

export default async function RequestsPage({
  searchParams,
}: {
  searchParams: SearchParams
}) {
  const filters = parseRequestFilters(await searchParams)
  return (
    <>
      <Greeting title="Return and exchange requests" />
      <RequestQueue filters={filters} />
    </>
  )
}
