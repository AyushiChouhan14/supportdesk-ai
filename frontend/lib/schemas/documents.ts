import { z } from "zod"

export const documentStatusSchema = z.enum([
  "queued",
  "processing",
  "ready",
  "failed",
])
export type DocumentStatus = z.infer<typeof documentStatusSchema>

export const documentSchema = z.object({
  id: z.string(),
  title: z.string(),
  filename: z.string(),
  kind: z.enum(["pdf", "markdown", "text"]),
  size_bytes: z.number().int().positive(),
  status: documentStatusSchema,
  error: z.string().nullable(),
  attempts: z.number().int().nonnegative(),
  chunk_count: z.number().int().nonnegative(),
  created_at: z.string(),
  updated_at: z.string(),
  processed_at: z.string().nullable(),
})
export type KnowledgeDocument = z.infer<typeof documentSchema>

export const documentListSchema = z.array(documentSchema)

export const uploadResultSchema = z.object({
  document: documentSchema,
  duplicate: z.boolean(),
})

/** Mirrors the server's limits so obvious mistakes fail before uploading. */
export const MAX_UPLOAD_BYTES = 5 * 1024 * 1024
export const ACCEPTED_EXTENSIONS = [".pdf", ".md", ".markdown", ".txt"]
export const ACCEPT_ATTRIBUTE =
  ".pdf,.md,.markdown,.txt,application/pdf,text/markdown,text/plain"

export function checkFile(file: File): string | null {
  const name = file.name.toLowerCase()
  if (!ACCEPTED_EXTENSIONS.some((extension) => name.endsWith(extension))) {
    return "Upload a PDF, Markdown (.md) or text (.txt) file."
  }
  if (file.size === 0) return "The file is empty."
  if (file.size > MAX_UPLOAD_BYTES) return "Files can be at most 5 MB."
  return null
}

export function isInProgress(status: DocumentStatus) {
  return status === "queued" || status === "processing"
}
