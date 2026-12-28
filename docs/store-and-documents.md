# Store and documents

[Back to README](../README.md)

## Store

Customers browse the catalogue at `/products` and follow their orders at `/orders`; each order page shows its items and a status timeline. Agents and admins can browse `/products` too.

- `GET /products` (paginated with `limit` and `offset`) and `GET /products/{id}` work for any signed-in user and only return the user's own store.
- `GET /orders` and `GET /orders/{id}` are for customers and only return their own orders. Another customer's order, another store's order and an unknown ID all return the same 404. Agents and admins get 403 for now.
- Store and order tables link through composite `(tenant_id, id)` foreign keys, so the database itself rejects, for example, an order item that points at another store's order or variant.
- Prices are integer paise; order timestamps are UTC and the browser shows them in the viewer's time zone.
- Product images are local placeholders in `frontend/public/products/`, one per category.

## Documents

Admins manage the knowledge base at `/admin/documents`: drag and drop (or choose) PDF, Markdown and text files, watch each one go from queued to ready, retry failures and delete documents. The page polls every 2 seconds while anything is queued or processing, and announces finished documents to screen readers.

- `GET /documents`, `POST /documents` (multipart field `file`, optional `title`), `POST /documents/{id}/reprocess` and `DELETE /documents/{id}` are admin-only. Agents and customers get 403; another store's document returns 404. The store always comes from the access token, never from the form.
- **Validation.** At most 5 MB (413 above that; the request is refused from its `Content-Length` before the body is read). The extension must be `.pdf`, `.md`, `.markdown` or `.txt`, and the content must match: a PDF must really be a PDF, open cleanly, not be password-protected and have at most 300 pages; text and Markdown must be UTF-8 with no binary bytes. Failures return 422 with a message the page shows as-is.
- **Duplicates.** Files are identified by the SHA-256 of their content per store. Uploading the same content again returns the existing document with `duplicate: true` (200) instead of storing a second copy. Another store can upload the same file.
- **Processing.** The API stores the file, creates the row as `queued` and enqueues a Celery task after the commit. The worker marks it `processing`, extracts text (per page for PDFs), splits it into chunks and embeds them with `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (384-dimensional, English and Hindi). It then replaces the document's chunks and marks it `ready` in one transaction, so reprocessing never duplicates chunks.
- **Chunking.** Sections follow Markdown headings (plus numbered or ALL-CAPS title lines in PDFs and text). Each chunk starts with its heading path, for example `Return and exchange policy > Items that can't be returned`, and the next chunk repeats about 24 tokens of the previous one. Every chunk is at most 128 tokens counted by the model's own tokenizer, because the model silently truncates anything longer. Repeated identical passages are stored once.
- **Failures and retries.** Problems that retrying can't fix (no text in a scanned PDF, missing file) fail at once with a readable reason. Other errors retry up to 5 attempts with exponential backoff and jitter (10 s doubling, capped at 10 minutes), then the document is marked `failed`. Tasks are acknowledged only after they finish, so a crashed worker's task is redelivered. Admins can retry a failed or ready document, or one stuck in queued or processing for over 15 minutes.
- Chunks link to their document through a composite `(tenant_id, document_id)` foreign key, so the database rejects a chunk pointing at another store's document.
- Chat search uses exact nearest-neighbour search filtered by `tenant_id`; it took about 7 ms over 12,000 chunks locally. There is deliberately no HNSW index yet: one index shared by all stores loses results when filtered by store, and in testing a repetitive 5 MB upload made it return only that file's chunks.

### Where uploaded files live

Files are saved on local disk at `UPLOAD_DIR/<store id>/<document id>.<pdf|md|txt>` (default `uploads/` in the repo root, ignored by git). The client's filename is only stored in the database, never used in a path. Files are written atomically (temporary file, then rename) with mode 0600 in 0700 directories.

The API process writes the file during the upload request. The Celery task receives only the store ID and document ID, loads the row filtered by store, and reads the file from the `storage_key` saved on that row. It also checks the file's SHA-256 against the row before processing. Both processes resolve `UPLOAD_DIR` relative to the repo root, so they find the same files however they're started. That works because locally both run on the same machine. Deleting a document removes its row, its chunks (by cascade) and then its file.
