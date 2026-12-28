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
    llm/            embedders, chat providers (OpenAI-compatible, mock), prompts, client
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

`make install` installs PyTorch and sentence-transformers (the `embeddings` extra, about 1 GB on disk). The worker uses them to embed documents and the API to embed chat questions. The model itself (about 0.5 GB) downloads from Hugging Face the first time either one needs it, so the first document or chat question takes longer. CI and the test suite install only `.[dev]` and use a fake embedder.

`make env` never overwrites an existing `.env`. Every demo user's password is the `SEED_DEMO_PASSWORD` value in your `.env`.

| Store ID | Users |
| --- | --- |
| `drapeo` | `admin@drapeo.demo`, `agent@drapeo.demo`, `customer@drapeo.demo`, `customer2@drapeo.demo`, `customer3@drapeo.demo` |
| `saanjh` | `admin@saanjh.demo`, `agent@saanjh.demo`, `customer@saanjh.demo`, `customer2@saanjh.demo`, `customer3@saanjh.demo` |

Each store gets 30 products with size and colour variants (some sold out) and 20 orders spread over its three customers. The orders cover every status, and each customer has orders delivered 5 and 30 days ago. Each store also gets four policy documents from `backend/app/db/policies/` (return and exchange, refund, shipping, size guide), which are queued for the worker to process. The seed matches rows by store ID, email, SKU, order number and document title, so running it again only adds what is missing. The one thing it changes is a policy whose file in `backend/app/db/policies/` was edited: the store's document with that title (the oldest, if there are several) gets the new text in place, keeping its ID, and is queued for processing again. Its old chunks keep answering until the worker swaps in the new ones. If the new text is already stored under another title, the seed stops with an error rather than create a duplicate.

## Run

```bash
make dev
```

This starts Postgres and Redis, applies migrations, then runs the API (`127.0.0.1:8000`), the Celery worker and the Next.js dev server (`localhost:3000`). Ctrl+C stops all three. The worker listens on the `celery` and `documents` queues with two processes; each process loads its own copy of the embedding model, and so does the API on its first chat question (about 4 seconds and 0.5 GB). Chat replies use the mock LLM until you set `LLM_PROVIDER=openai` (see [Support chat](#support-chat)). Unlike the API, the worker doesn't reload on code changes, so restart `make dev` (or `make worker`) after changing worker code.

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
- Chat search uses exact nearest-neighbour search filtered by `tenant_id`; it took about 7 ms over 12,000 chunks locally. There is deliberately no HNSW index yet: one index shared by all stores loses results when filtered by store, and in testing a repetitive 5 MB upload made it return only that file's chunks.

### Where uploaded files live

Files are saved on local disk at `UPLOAD_DIR/<store id>/<document id>.<pdf|md|txt>` (default `uploads/` in the repo root, ignored by git). The client's filename is only stored in the database, never used in a path. Files are written atomically (temporary file, then rename) with mode 0600 in 0700 directories.

The API process writes the file during the upload request. The Celery task receives only the store ID and document ID, loads the row filtered by store, and reads the file from the `storage_key` saved on that row. It also checks the file's SHA-256 against the row before processing. Both processes resolve `UPLOAD_DIR` relative to the repo root, so they find the same files however they're started. That works because locally both run on the same machine. Deleting a document removes its row, its chunks (by cascade) and then its file.

## Support chat

Customers chat at `/support`. Replies stream word by word with numbered citations; each number opens the policy passage it came from. Customers can stop a reply, retry a stopped or failed one, rate replies with thumbs up or down, and ask for a person. Agents and admins can't use the chat (403), and a customer only ever sees their own conversations: another customer's or another store's conversation returns the same 404 as an unknown one.

- **Endpoints** (customer only): `POST /conversations` (reuses the latest empty one), `GET /conversations`, `GET /conversations/{id}`, `POST /conversations/{id}/messages` and `POST /conversations/{id}/retry` (both stream server-sent events), `POST /conversations/{id}/handoff`, `PUT` and `DELETE /messages/{id}/feedback`.
- **Events.** `start` (the saved question), `sources` (sent before the first word of a sourced answer), `token` (text to append), then `done` with the saved reply, or `error`. Closing the connection is the Stop button: the server saves what was written as a `stopped` reply and releases the conversation.
- **One reply at a time.** A Redis lock per conversation returns 409 while a reply is being written, and each customer may send `CHAT_MAX_MESSAGES_PER_WINDOW` messages per `CHAT_WINDOW_SECONDS` (429). Both fail closed (503) if Redis is down.
- **Language.** Replies are in the language of the question: English, Hindi (Devanagari) or Hinglish (romanized Hindi, detected from common Hindi words).

### How an answer is found

1. **Search.** The question is embedded twice: as written, and as its key words with filler ("kitne din me kar sakte hai") removed, which brings Hinglish much closer to the English policies. Each version finds its 20 nearest chunks by cosine similarity. Full-text search (PostgreSQL's `simple` configuration, which works the same for every language) finds up to 20 chunks sharing a key word. Every query is filtered by the customer's store.
2. **Romanized Hindi.** The embedding model learned Hindi in Devanagari, not in Latin script. A question with no English words, like "paise wapas kab aayenge?", scored 0.24 at best against the English refund policy and matched no words. A small glossary of common support words (`HINGLISH_GLOSSARY` in `app/services/retrieval.py`; wapas = return, paise wapas = refund, naap = size…) adds an English version of the question as a third search. With it that question finds the refund timing section at 0.72.
3. **Merge.** The lists are combined with reciprocal rank fusion (each chunk scores the sum of 1 / (60 + rank) over the lists that found it). Ranks are combined rather than scores, because cosine similarity and full-text rank aren't comparable. A search version whose best match is below the evidence threshold is left out of the merge, because its ranking is noise. The top 6 chunks go to the model.
4. **Evidence check.** If the best cosine similarity of any version is below **0.37**, evidence is weak: the reply says the answer wasn't found and offers a person, in the customer's language, and the LLM isn't called at all.
5. **Answer.** Otherwise the LLM answers from the numbered sources only. It is told to reply exactly `NO_ANSWER` if they don't answer the question. The server holds back the start of the reply until it can't be `NO_ANSWER`; if it is, the customer gets the same weak-evidence reply. Citations are checked against the sources actually sent, so an invented `[9]` never becomes a link.

**Choosing 0.37.** `backend/tests/retrieval_cases.py` has 39 answerable questions (15 English, 5 Hindi, 7 mixed Hinglish, 12 romanized Hindi with no English words) and 17 unanswerable ones, several deliberately close to the policies (cash on delivery, UPI, gift cards, changing the address). With the real model on the seeded policies, every answerable question scored at least 0.406, and every unanswerable one at most 0.352 except two near misses: "Do you accept cash on delivery?" (0.47) and "Can I change the delivery address after ordering?" (0.53). Those share words with the shipping policy, so no similarity threshold separates them from real questions; the `NO_ANSWER` instruction is what catches them. 0.37 sits in the gap between 0.352 and 0.406. Eight romanized-Hindi questions were written after the glossary was tuned and run once, unchanged: six of the eight were found. Four questions are known misses and get the offer of a person: two because the one-sentence shipping-charges section isn't close to "delivery cost" even in English, two because their words aren't in the glossary. Re-run the check after changing the model, the policies, the glossary or the threshold:

```bash
cd backend && RUN_MODEL_TESTS=1 .venv/bin/pytest -q tests/test_retrieval_model.py
```

### Order questions

Questions about the customer's own orders ("mera order kahan hai?", "where is my order?", "can I return DRP-10003?") share few words with the policies, so the 0.37 gate would stop them before the LLM. Code routes them first (`app/services/intent.py`):

- **To the order tools, skipping the gate:** a message with an order number, "my / mera / मेरा" followed within three words by an order or a product (order, parcel, kurta, jeans…), an order or parcel near "where / when / kahan / kab / status / track", or "I ordered / maine order…". A missing-item complaint also goes to the tools: a negation ("not / didn't / nahi / नहीं") within three words of an arrival verb ("arrived / received / aaya / mila / पहुंचा / delivery hui") and within six words of an order or product, as in "kurta nahi aaya", "parcel nahi mila", "The parcel hasn't arrived yet" or "पार्सल अभी तक नहीं मिला". The complaint rule skips hypotheticals ("if / agar / अगर"), so "agar kurta fit nahi aaya toh exchange ho sakta hai?" and "What if the parcel doesn't arrive?" stay with the documents, as do "refund nahi mila, kitne din lagte hain?" (a refund isn't something that arrives) and "cash on delivery nahi hai kya?". A test checks that it fires on none of the labelled policy questions. The same goes for a follow-up to a reply that used the tools: a message that points back ("and for this one?", "aur iska?", "वो") or is five words or fewer ("kab tak aayega?").
- **Fallback.** If the model answers `NO_ANSWER` (it's told to for anything that isn't about the customer's own orders, such as "Can I cancel my order after it has shipped?" asked as a general policy question), the message goes on to the documents as usual. After a reply that used the tools, a message the documents only weakly match is tried with the tools before the customer is offered a person.
- **Tools** (`app/services/order_tools.py`): `list_my_orders(limit)`, `get_order_status(order_number)`, `check_return_eligibility(order_number, item_number?, request=return|exchange, new_size?)`. They are read-only. The store and customer come from the verified token through a `ToolContext`; the argument models forbid extra fields, so a `tenant_id` or `customer_id` written by the model is rejected and nothing runs. Another customer's or another store's order returns the same `order_not_found` as an unknown number. Results give dates in India time, money from paise as rupees, and numbered items.
- **Limits.** At most **4 tool calls per message**, counted over every round and including invalid calls. Calls past the limit get a `limit_reached` result and don't run, and the next model call is sent with `tool_choice: "none"`, so a reply makes at most 5 model calls. Every call is logged (`tool call`: tool, outcome, call number, duration, validated arguments; never message text or raw arguments) and kept on the reply in `messages.tool_calls` (name, outcome, arguments, the orders it returned; not the results). Usage of every round is summed into the reply's one `llm_usage` row.
- **History.** The last 6 messages go with every order question, plus a `<recent_lookups>` block, built by code from the validated order numbers that earlier replies looked up, so "this one" can be resolved. If it's still unclear, the model is told to ask.
- **Eligibility is decided in code** (`app/core/returns.py`, a pure function of its arguments including `now`); the model is told to repeat the decision and explanation, never change it, and that it can't approve or start anything. Checks, in order: the order is delivered (not cancelled), the item isn't innerwear (no returns or exchanges), the 14-day window is open, and for an exchange the new size exists for the same product and colour, differs from the one ordered and is in stock (otherwise a return for a refund is suggested).
- **How the 14 days are counted.** Calendar days in India time (IST, UTC+05:30; India has no daylight saving). The delivery date in IST is day 0, and day 14 is the last day, until 23:59:59 IST. A kurta delivered on 1 March at 23:30 IST can be returned until 15 March 23:59:59 IST and not from 16 March 00:00 IST. A parcel delivered on 1 March at 20:00 UTC was delivered on 2 March in India, so its window runs to 16 March. Tool results include `last_return_date`, so the model never does date arithmetic. The return policy document says the same thing in plain words (delivery date is day 0, delivered 1 March → until 11:59 pm IST on 15 March), so a policy answer and a tool answer agree.

Replies answered with the tools have `evidence: "tools"` and no sources.

### LLM

- `LLM_PROVIDER=mock` (the default) needs no key: it quotes the first sentence of the best source in the customer's language, so the whole flow works offline. For order questions it calls one tool chosen by keywords (eligibility or status when an order number is named or was just looked up, otherwise the order list) and then states what the tool returned, in English. It is refused when `APP_ENV=production`.
- `LLM_PROVIDER=openai` streams from any OpenAI-compatible `/chat/completions` endpoint (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`).
- **Timeouts.** Connect, first word, gap between words and whole reply are each limited (`LLM_*_TIMEOUT_SECONDS`).
- **Retries.** Before the first word arrives, rate-limit, server and timeout errors are retried `LLM_MAX_RETRIES` times with jittered exponential backoff. Then `LLM_FALLBACK_MODEL` is tried, if set. A reply that breaks off midway is never retried automatically, because the customer has already read part of it; it's saved as failed with a Retry button.
- **Logging.** Every reply is logged and stored in `llm_usage`: provider, model, prompt and completion tokens (estimated at 4 characters per token when the provider doesn't report them), first-word and total latency, attempts and fallback use. Questions, replies and API keys are never logged.
- **Untrusted text.** Policy passages, earlier messages and the question are escaped and wrapped in tags the system prompt calls data, not instructions; so are tool results. The only tools are the three read-only order lookups. The model can't write anything, and it can't approve or promise refunds. The browser renders replies as plain text.

The handoff button only records the request (`status` and `handoff_requested_at` on the conversation); agents see and answer handoffs in a later phase. The model can't request a return, exchange or refund yet; it explains the decision and says a support agent will arrange it.

## Before deployment

- **Per-IP login rate limit behind a proxy.** The per-IP limit keys on `request.client.host`. Behind the Next.js rewrite or a load balancer, that is the proxy's address, so all users share one bucket and a single noisy client can lock everyone out of sign-in. Before deploying, run uvicorn with `--proxy-headers --forwarded-allow-ips=<your proxy's IPs>` (never `*`), make sure the outermost proxy overwrites `X-Forwarded-For` instead of appending what the client sent, and add a test that a spoofed `X-Forwarded-For` from an untrusted peer is ignored.
- **Shared storage for uploads.** `UPLOAD_DIR` is local disk, which only works while the API and the worker share a machine. On separate hosts or containers, mount the same volume at `UPLOAD_DIR` in both, or replace `LocalFileStorage` (`app/core/storage.py`) with object storage such as S3 and keep the same key layout. Back it up with the database: a ready document's chunks survive without the file, but it can't be reprocessed.
- **Pin and pre-download the embedding model.** Set `EMBEDDING_MODEL_REVISION` to a commit hash and download the model into the worker image at build time, so workers don't fetch from Hugging Face on start and vectors don't change silently. Changing the model means re-embedding every document.
- **Worker sizing.** Each worker process holds the model in memory (about 0.5 GB). A maximum-size 5 MB text file took about 2 minutes on a laptop CPU; the task's time limit is 10 minutes. Scale the `documents` queue separately from other tasks.
- **API sizing.** Each API process loads the embedding model for chat questions (about 0.5 GB), so count it when choosing the number of uvicorn workers.
- **Streaming through proxies.** Chat replies are server-sent events. The API sends `Cache-Control: no-cache, no-transform` and `X-Accel-Buffering: no`; any other proxy in front of it must not buffer `text/event-stream` responses or time out an open reply in under `LLM_TOTAL_TIMEOUT_SECONDS`.
- **A real LLM.** Set `LLM_PROVIDER=openai` with a key from a secret store. The mock provider is refused in production.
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

The suite forces `EMBEDDING_PROVIDER=fake`, `LLM_PROVIDER=mock` and a temporary `UPLOAD_DIR`, so it never downloads the model, calls an LLM or touches `uploads/`. Ingestion and retry tests run the real service and the Celery task (eagerly) with the fake embedder. Chat tests use a keyword embedder and scripted LLM providers to cover streaming, stop, retries, fallback, timeouts and permissions, including `NO_ANSWER` split at every position, one character at a time, cut off half-way or followed by an error, on both the document and the tools routes; scripted tool calls cover routing past the gate, the 4-call limit, follow-ups and arguments that try to name another customer or store. Eligibility has pure unit tests for day 14, day 15, the IST date boundary, innerwear and out-of-stock exchanges. Opt-in tests load the real model: one checks its dimension, 128-token limit and a Hindi question; the other checks every labelled chat question against the seeded policies (see [Choosing 0.37](#how-an-answer-is-found)):

```bash
cd backend && RUN_MODEL_TESTS=1 .venv/bin/pytest -q tests/test_embeddings.py tests/test_retrieval_model.py
```

Playwright mocks the API, including the event stream; one test replaces `fetch` with a stream that stays open so Stop can be tested mid-reply.

## New migration

```bash
cd backend && .venv/bin/alembic revision --autogenerate -m "describe change"
```

`tests/test_database.py::test_models_match_migrations` fails if models and migrations drift apart.
