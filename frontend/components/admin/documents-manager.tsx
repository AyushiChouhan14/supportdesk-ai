"use client"

import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from "@tanstack/react-query"
import {
  CheckCircle2,
  FileText,
  Loader2,
  RotateCcw,
  Trash2,
  Upload,
  XCircle,
} from "lucide-react"
import { useEffect, useId, useRef, useState } from "react"

import { useAuth } from "@/components/auth/auth-provider"
import { useCurrentUser } from "@/components/auth/current-user"
import { EmptyState, ErrorState, LoadingState } from "@/components/state-views"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { ApiError } from "@/lib/api"
import { formatBytes, formatDateTime } from "@/lib/format"
import {
  ACCEPT_ATTRIBUTE,
  checkFile,
  documentListSchema,
  documentSchema,
  isInProgress,
  uploadResultSchema,
  type DocumentStatus,
  type KnowledgeDocument,
} from "@/lib/schemas/documents"

const POLL_MS = 2000

const STATUS_LABEL: Record<DocumentStatus, string> = {
  queued: "Queued",
  processing: "Processing",
  ready: "Ready",
  failed: "Failed",
}

const STATUS_VARIANT: Record<
  DocumentStatus,
  "default" | "secondary" | "destructive"
> = {
  queued: "secondary",
  processing: "secondary",
  ready: "default",
  failed: "destructive",
}

const KIND_LABEL: Record<KnowledgeDocument["kind"], string> = {
  pdf: "PDF",
  markdown: "Markdown",
  text: "Text",
}

type UploadItem = {
  key: string
  name: string
  state: "waiting" | "uploading" | "added" | "duplicate" | "error"
  message?: string
}

function errorMessage(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback
}

export function DocumentsManager() {
  const user = useCurrentUser()
  const { request, requestNoContent } = useAuth()
  const queryClient = useQueryClient()
  const queryKey: QueryKey = ["tenant", user.tenant.id, "admin", "documents"]
  const [announcement, setAnnouncement] = useState("")

  const documents = useQuery({
    queryKey,
    queryFn: () => request("/documents", documentListSchema),
    retry: false,
    // Keep polling while the worker has something to do, then stop.
    refetchInterval: (query) =>
      query.state.data?.some((d) => isInProgress(d.status)) ? POLL_MS : false,
  })

  useStatusAnnouncements(documents.data, setAnnouncement)

  const replaceInCache = (document: KnowledgeDocument) => {
    queryClient.setQueryData<KnowledgeDocument[]>(queryKey, (current) => {
      if (!current) return [document]
      const exists = current.some((d) => d.id === document.id)
      return exists
        ? current.map((d) => (d.id === document.id ? document : d))
        : [document, ...current]
    })
  }

  return (
    <div className="flex flex-col gap-4">
      <p role="status" aria-live="polite" className="sr-only">
        {announcement}
      </p>
      <UploadCard
        upload={async (file) => {
          const body = new FormData()
          body.append("file", file)
          const result = await request("/documents", uploadResultSchema, {
            method: "POST",
            body,
          })
          replaceInCache(result.document)
          return result
        }}
        onFinished={() => void queryClient.invalidateQueries({ queryKey })}
      />

      <Card role="region" aria-labelledby="documents-title">
        <CardHeader>
          <CardTitle id="documents-title">Documents</CardTitle>
          <CardDescription>
            The assistant answers policy questions from ready documents.
          </CardDescription>
        </CardHeader>
        <CardContent aria-busy={documents.isPending}>
          {documents.isPending ? (
            <LoadingState label="Loading documents…" />
          ) : documents.isError ? (
            <ErrorState
              title="Couldn't load documents"
              message={documents.error.message}
              onRetry={() => void documents.refetch()}
            />
          ) : documents.data.length === 0 ? (
            <EmptyState
              title="No documents yet"
              description="Upload your return, refund, shipping or size policies to get started."
            />
          ) : (
            <ul
              className="flex flex-col divide-y"
              aria-label="Uploaded documents"
            >
              {documents.data.map((document) => (
                <DocumentRow
                  key={document.id}
                  document={document}
                  reprocess={async () => {
                    const updated = await request(
                      `/documents/${document.id}/reprocess`,
                      documentSchema,
                      { method: "POST" }
                    )
                    replaceInCache(updated)
                    setAnnouncement(`${document.title} queued for processing.`)
                  }}
                  remove={async () => {
                    await requestNoContent(`/documents/${document.id}`, {
                      method: "DELETE",
                    })
                    queryClient.setQueryData<KnowledgeDocument[]>(
                      queryKey,
                      (current) => current?.filter((d) => d.id !== document.id)
                    )
                    setAnnouncement(`${document.title} deleted.`)
                  }}
                />
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

/** Tells screen reader users when a document finishes, without re-reading the list. */
function useStatusAnnouncements(
  documents: KnowledgeDocument[] | undefined,
  announce: (message: string) => void
) {
  const previous = useRef<Map<string, DocumentStatus> | null>(null)
  useEffect(() => {
    if (!documents) return
    const before = previous.current
    previous.current = new Map(documents.map((d) => [d.id, d.status]))
    if (!before) return
    const finished = documents.filter(
      (d) => before.get(d.id) !== d.status && !isInProgress(d.status)
    )
    if (finished.length > 0) {
      announce(
        finished
          .map((d) =>
            d.status === "ready"
              ? `${d.title} is ready.`
              : `${d.title} failed to process.`
          )
          .join(" ")
      )
    }
  }, [documents, announce])
}

function UploadCard({
  upload,
  onFinished,
}: {
  upload: (file: File) => Promise<{ duplicate: boolean }>
  onFinished: () => void
}) {
  const inputId = useId()
  const hintId = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const [items, setItems] = useState<UploadItem[]>([])
  const [busy, setBusy] = useState(false)

  const update = (key: string, patch: Partial<UploadItem>) =>
    setItems((current) =>
      current.map((item) => (item.key === key ? { ...item, ...patch } : item))
    )

  async function handleFiles(fileList: FileList | null) {
    const files = Array.from(fileList ?? [])
    if (files.length === 0 || busy) return
    const batch = files.map((file, index) => ({
      file,
      key: `${Date.now()}-${index}-${file.name}`,
      problem: checkFile(file),
    }))
    setItems(
      batch.map(({ key, file, problem }) =>
        problem
          ? { key, name: file.name, state: "error", message: problem }
          : { key, name: file.name, state: "waiting" }
      )
    )
    setBusy(true)
    // One at a time keeps the request size predictable and the results in order.
    for (const { key, file, problem } of batch) {
      if (problem) continue
      update(key, { state: "uploading" })
      try {
        const result = await upload(file)
        update(key, {
          state: result.duplicate ? "duplicate" : "added",
          message: result.duplicate
            ? "Already uploaded. Kept the existing copy."
            : "Uploaded. Processing will start shortly.",
        })
      } catch (error) {
        update(key, {
          state: "error",
          message: errorMessage(error, "Upload failed. Please try again."),
        })
      }
    }
    setBusy(false)
    onFinished()
    if (inputRef.current) inputRef.current.value = ""
  }

  return (
    <Card role="region" aria-labelledby="upload-title">
      <CardHeader>
        <CardTitle id="upload-title">Upload documents</CardTitle>
        <CardDescription id={hintId}>
          PDF, Markdown or plain text, up to 5 MB each. Same content is only
          stored once.
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div
          data-testid="dropzone"
          data-dragging={dragging || undefined}
          onDragEnter={(event) => {
            event.preventDefault()
            setDragging(true)
          }}
          onDragOver={(event) => {
            event.preventDefault()
            event.dataTransfer.dropEffect = busy ? "none" : "copy"
          }}
          onDragLeave={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node)) {
              setDragging(false)
            }
          }}
          onDrop={(event) => {
            event.preventDefault()
            setDragging(false)
            void handleFiles(event.dataTransfer.files)
          }}
          className="flex flex-col items-center gap-3 rounded-xl border-2 border-dashed border-border px-4 py-8 text-center transition-colors data-dragging:border-primary data-dragging:bg-primary/5"
        >
          <Upload className="size-6 text-muted-foreground" aria-hidden />
          <p className="text-sm text-muted-foreground">
            Drag and drop files here, or
          </p>
          <input
            ref={inputRef}
            id={inputId}
            type="file"
            multiple
            accept={ACCEPT_ATTRIBUTE}
            className="sr-only"
            tabIndex={-1}
            aria-label="Files to upload"
            aria-describedby={hintId}
            onChange={(event) => void handleFiles(event.target.files)}
          />
          <Button
            variant="outline"
            className="h-10"
            disabled={busy}
            aria-describedby={hintId}
            onClick={() => inputRef.current?.click()}
          >
            {busy ? "Uploading…" : "Choose files"}
          </Button>
        </div>

        {items.length > 0 ? (
          <ul
            className="flex flex-col gap-2"
            aria-label="Upload results"
            aria-live="polite"
          >
            {items.map((item) => (
              <UploadResultRow key={item.key} item={item} />
            ))}
          </ul>
        ) : null}
      </CardContent>
    </Card>
  )
}

function UploadResultRow({ item }: { item: UploadItem }) {
  const icon =
    item.state === "error" ? (
      <XCircle className="size-4 shrink-0 text-destructive" aria-hidden />
    ) : item.state === "added" || item.state === "duplicate" ? (
      <CheckCircle2 className="size-4 shrink-0 text-primary" aria-hidden />
    ) : (
      <Loader2
        className="size-4 shrink-0 animate-spin text-muted-foreground motion-reduce:animate-none"
        aria-hidden
      />
    )
  const status =
    item.state === "waiting"
      ? "Waiting…"
      : item.state === "uploading"
        ? "Uploading…"
        : item.message
  return (
    <li className="flex items-start gap-2 text-sm">
      <span className="mt-0.5">{icon}</span>
      <span className="min-w-0">
        <span className="block truncate font-medium">{item.name}</span>
        <span
          className={
            item.state === "error"
              ? "text-destructive"
              : "text-muted-foreground"
          }
        >
          {status}
        </span>
      </span>
    </li>
  )
}

function DocumentRow({
  document,
  reprocess,
  remove,
}: {
  document: KnowledgeDocument
  reprocess: () => Promise<void>
  remove: () => Promise<void>
}) {
  const [confirming, setConfirming] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const deleteRef = useRef<HTMLButtonElement>(null)
  const titleId = useId()

  useEffect(() => {
    if (confirming) cancelRef.current?.focus()
  }, [confirming])

  const reprocessMutation = useMutation({
    mutationFn: reprocess,
    onMutate: () => setActionError(null),
    onError: (error) =>
      setActionError(errorMessage(error, "Couldn't retry. Please try again.")),
  })
  const deleteMutation = useMutation({
    mutationFn: remove,
    onMutate: () => setActionError(null),
    onError: (error) => {
      setConfirming(false)
      setActionError(errorMessage(error, "Couldn't delete. Please try again."))
      deleteRef.current?.focus()
    },
  })

  const inProgress = isInProgress(document.status)
  const details = [
    KIND_LABEL[document.kind],
    formatBytes(document.size_bytes),
    `Added ${formatDateTime(document.created_at)}`,
  ]
  if (document.status === "ready") {
    details.push(
      `${document.chunk_count} passage${document.chunk_count === 1 ? "" : "s"}`
    )
  }

  return (
    <li
      className="flex flex-col gap-3 py-3 sm:flex-row sm:items-start sm:justify-between"
      aria-labelledby={titleId}
      data-testid="document-row"
    >
      <div className="flex min-w-0 gap-3">
        <FileText
          className="mt-0.5 size-5 shrink-0 text-muted-foreground"
          aria-hidden
        />
        <div className="flex min-w-0 flex-col gap-1">
          <span className="flex flex-wrap items-center gap-2">
            <span id={titleId} className="font-medium break-words">
              {document.title}
            </span>
            <Badge variant={STATUS_VARIANT[document.status]}>
              {inProgress ? (
                <Loader2
                  className="animate-spin motion-reduce:animate-none"
                  aria-hidden
                />
              ) : null}
              {STATUS_LABEL[document.status]}
            </Badge>
          </span>
          <span className="truncate text-sm text-muted-foreground">
            {document.filename}
          </span>
          <span className="text-sm text-muted-foreground">
            {details.join(" · ")}
          </span>
          {document.error ? (
            <span
              className={
                document.status === "failed"
                  ? "text-sm text-destructive"
                  : "text-sm text-muted-foreground"
              }
            >
              {document.error}
            </span>
          ) : null}
          {actionError ? (
            <span role="alert" className="text-sm text-destructive">
              {actionError}
            </span>
          ) : null}
        </div>
      </div>

      <div className="flex shrink-0 flex-wrap items-center gap-2 sm:justify-end">
        {confirming ? (
          <>
            <span className="text-sm">Delete this document?</span>
            <Button
              ref={cancelRef}
              variant="outline"
              size="sm"
              onClick={() => {
                setConfirming(false)
                deleteRef.current?.focus()
              }}
            >
              Cancel
            </Button>
            <Button
              variant="destructive"
              size="sm"
              disabled={deleteMutation.isPending}
              onClick={() => deleteMutation.mutate()}
            >
              {deleteMutation.isPending ? "Deleting…" : "Delete"}
            </Button>
          </>
        ) : (
          <>
            {!inProgress ? (
              <Button
                variant="outline"
                size="sm"
                disabled={reprocessMutation.isPending}
                aria-label={`${document.status === "failed" ? "Retry" : "Reprocess"} ${document.title}`}
                onClick={() => reprocessMutation.mutate()}
              >
                <RotateCcw aria-hidden />
                {document.status === "failed" ? "Retry" : "Reprocess"}
              </Button>
            ) : null}
            <Button
              ref={deleteRef}
              variant="ghost"
              size="sm"
              aria-label={`Delete ${document.title}`}
              onClick={() => setConfirming(true)}
            >
              <Trash2 aria-hidden />
              Delete
            </Button>
          </>
        )}
      </div>
    </li>
  )
}
