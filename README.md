# SupportDesk AI

Monorepo for Drapeo customer support: Next.js frontend, FastAPI backend, PostgreSQL + pgvector, Redis and Celery. Project rules live in `AGENTS.md`; the product spec is `docs/SPEC.md`.

```text
backend/
  app/
    api/routes/     thin HTTP routes
    core/           settings, logging, middleware, security
    db/             async engine/session, seed
    models/         SQLAlchemy models (all spec tables)
    schemas/        Pydantic request/response models
    repositories/   database access (tenant-filtered)
    services/       business rules
    workers/        Celery app and tasks (document ingestion)
    llm/            embedders (real and fake); LLM providers in a later phase
  alembic/          migrations
  tests/
frontend/           Next.js App Router, Tailwind, shadcn/ui, TanStack Query, Zod
  e2e/              Playwright tests
docker-compose.yml  pgvector/pgvector:pg16 + Redis
```

## Prerequisites

- Python 3.12
- Node.js 22
- Docker Desktop (or Docker Engine + Compose)

Postgres is published on host port **54320** (not 5432) so it never collides with a locally installed Postgres.

## First-time setup

```bash
make env                                   # creates .env from .env.example with random secrets
cp frontend/.env.example frontend/.env.local
make install                               # backend venv (with the embedding model libs), npm ci, Playwright Chromium
make migrate                               # starts db/redis, then alembic upgrade head
make seed                                  # two demo tenants: catalog, orders, policy documents
```

`make install` installs PyTorch and sentence-transformers for the Celery worker (the `embeddings` extra, about 1 GB on disk). The model itself (about 0.5 GB) downloads from Hugging Face the first time the worker processes a document, so the first document takes a minute longer. CI and the test suite install only `.[dev]` and use a fake embedder.

`make env` never overwrites an existing `.env`. Every demo user's password is the `SEED_DEMO_PASSWORD` value in your `.env`.

| Store ID | Users |
| --- | --- |
| `drapeo` | `admin@drapeo.demo`, `agent@drapeo.demo`, `customer@drapeo.demo`, `customer2@drapeo.demo`, `customer3@drapeo.demo` |
| `saanjh` | `admin@saanjh.demo`, `agent@saanjh.demo`, `customer@saanjh.demo`, `customer2@saanjh.demo`, `customer3@saanjh.demo` |

Each store gets 30 products with size and colour variants (some sold out) and 20 orders spread over its three customers. The orders cover every status, and each customer has orders delivered 5 and 30 days ago. Each store also gets four policy documents from `backend/app/db/policies/` (return and exchange, refund, shipping, size guide), which are queued for the worker to process. The seed matches rows by store ID, email, SKU, order number and document content hash, so running it again only adds what is missing and never changes existing rows.

## Run

```bash
make dev
```

This starts Postgres and Redis, applies migrations, then runs the API (`127.0.0.1:8000`), the Celery worker and the Next.js dev server (`localhost:3000`). Ctrl+C stops all three. The worker listens on the `celery` and `documents` queues with two processes; each process loads its own copy of the embedding model. Unlike the API, the worker doesn't reload on code changes, so restart `make dev` (or `make worker`) after changing worker code.

- App: http://localhost:3000
- Health via the frontend proxy: http://localhost:3000/api/health and http://localhost:3000/api/ready
- Health direct: http://localhost:8000/health and http://localhost:8000/ready

The browser only calls `/api/*`; Next.js rewrites it to `BACKEND_URL` (default `http://localhost:8000`). `BACKEND_URL` is read at `next dev` start and at `next build`.

Stop the containers with `make down`.

## Auth

Sign in at http://localhost:3000/login with the store ID `drapeo` or `saanjh`, or create a customer account at http://localhost:3000/signup. Customers land on `/account`, agents on `/agent` and admins on `/admin`. Admins add agents at `/admin/agents`.

- Passwords are hashed with Argon2id. Emails are stored lowercase and are unique per store.
- `POST /auth/login` returns a 15-minute JWT access token, which the browser keeps in memory only. It also sets an httpOnly, `SameSite=Strict` refresh cookie scoped to `/api/auth`.
- Every `POST /auth/refresh` rotates the refresh token. If an already-rotated token is presented again, the whole session is revoked. `POST /auth/logout` revokes the session and clears the cookie.
- Each request re-reads the user's role from the database, so a demoted user loses access immediately.
- Login is rate limited in Redis: `LOGIN_MAX_FAILURES` failed attempts per store and email, plus `LOGIN_IP_MAX_ATTEMPTS` attempts per IP, within each `LOGIN_WINDOW_SECONDS` window. If Redis is down, login returns 503 rather than running without limits.
- `REFRESH_COOKIE_SECURE=false` is only for local http. Keep it `true` (the default) anywhere served over HTTPS.

Clear a local lockout:

```bash
docker compose exec -T redis sh -c 'redis-cli -n 0 --scan --pattern "rl:login:*" | xargs -r redis-cli -n 0 del'
```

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
- Search (next phase) should use exact nearest-neighbour search filtered by `tenant_id`; it took about 7 ms over 12,000 chunks locally. There is deliberately no HNSW index yet: one index shared by all stores loses results when filtered by store, and in testing a repetitive 5 MB upload made it return only that file's chunks.

### Where uploaded files live

Files are saved on local disk at `UPLOAD_DIR/<store id>/<document id>.<pdf|md|txt>` (default `uploads/` in the repo root, ignored by git). The client's filename is only stored in the database, never used in a path. Files are written atomically (temporary file, then rename) with mode 0600 in 0700 directories.

The API process writes the file during the upload request. The Celery task receives only the store ID and document ID, loads the row filtered by store, and reads the file from the `storage_key` saved on that row. It also checks the file's SHA-256 against the row before processing. Both processes resolve `UPLOAD_DIR` relative to the repo root, so they find the same files however they're started. That works because locally both run on the same machine. Deleting a document removes its row, its chunks (by cascade) and then its file.

## Before deployment

- **Per-IP login rate limit behind a proxy.** The per-IP limit keys on `request.client.host`. Behind the Next.js rewrite or a load balancer, that is the proxy's address, so all users share one bucket and a single noisy client can lock everyone out of sign-in. Before deploying, run uvicorn with `--proxy-headers --forwarded-allow-ips=<your proxy's IPs>` (never `*`), make sure the outermost proxy overwrites `X-Forwarded-For` instead of appending what the client sent, and add a test that a spoofed `X-Forwarded-For` from an untrusted peer is ignored.
- **Shared storage for uploads.** `UPLOAD_DIR` is local disk, which only works while the API and the worker share a machine. On separate hosts or containers, mount the same volume at `UPLOAD_DIR` in both, or replace `LocalFileStorage` (`app/core/storage.py`) with object storage such as S3 and keep the same key layout. Back it up with the database: a ready document's chunks survive without the file, but it can't be reprocessed.
- **Pin and pre-download the embedding model.** Set `EMBEDDING_MODEL_REVISION` to a commit hash and download the model into the worker image at build time, so workers don't fetch from Hugging Face on start and vectors don't change silently. Changing the model means re-embedding every document.
- **Worker sizing.** Each worker process holds the model in memory (about 0.5 GB). A maximum-size 5 MB text file took about 2 minutes on a laptop CPU; the task's time limit is 10 minutes. Scale the `documents` queue separately from other tasks.
- **Vector index at scale.** Exact search per store is fine for thousands of chunks. Before adding an HNSW index, measure recall with store filtering (pgvector's iterative index scans, or a separate index per large store).

## Checks

```bash
make test       # backend pytest (separate *_test database) + Playwright e2e
make lint       # ruff check + ruff format --check + eslint + tsc --noEmit
make build      # next build
make migrate    # alembic upgrade head
make seed       # load the demo tenants (refuses when APP_ENV=production)
```

Run pieces directly:

```bash
cd backend && .venv/bin/pytest -q
cd backend && .venv/bin/ruff check .
cd frontend && npm run typecheck && npm run lint && npm run build
cd frontend && npm run test:e2e
```

Backend tests refuse to run unless `TEST_DATABASE_URL` points at a database whose name ends in `_test` and differs from `DATABASE_URL`. The test database is created and migrated automatically, and each test runs inside a transaction that is rolled back. Rate-limit tests use `TEST_REDIS_URL` (default: Redis database 15). The suite flushes that database, so it refuses to run if `TEST_REDIS_URL` matches `REDIS_URL` or either Celery URL.

The suite forces `EMBEDDING_PROVIDER=fake` and a temporary `UPLOAD_DIR`, so it never downloads the model or touches `uploads/`. Ingestion and retry tests run the real service and the Celery task (eagerly) with the fake embedder. One opt-in test loads the real model and checks its dimension, its 128-token limit and that a Hindi question finds the innerwear rule:

```bash
cd backend && RUN_MODEL_TESTS=1 .venv/bin/pytest -q tests/test_embeddings.py
```

## New migration

```bash
cd backend && .venv/bin/alembic revision --autogenerate -m "describe change"
```

`tests/test_database.py::test_models_match_migrations` fails if models and migrations drift apart.
