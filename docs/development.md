# Development guide

[Back to README](../README.md)

Monorepo for Drapeo customer support: Next.js frontend, FastAPI backend, PostgreSQL + pgvector, Redis and Celery. Project rules live in [`AGENTS.md`](../AGENTS.md); the product spec is [`docs/SPEC.md`](SPEC.md).

## Project layout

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
    workers/        Celery app and tasks (document ingestion, ticket suggestions)
    llm/            embedders, chat providers (OpenAI-compatible, mock), prompts, client
  alembic/          migrations
  tests/
frontend/           Next.js App Router, Tailwind, shadcn/ui, TanStack Query, Zod
  e2e/              Playwright tests and a mock backend for proxy.ts
  proxy.ts          frame-ancestors headers (the widget's allowed sites)
  public/widget.js  the embed script
demo/widget/        a stand-in store page that embeds the widget (make widget-demo)
docker-compose.yml  pgvector/pgvector:pg16 + Redis
```

## Prerequisites

- Python 3.12
- Node.js 22
- Docker Desktop (or Docker Engine + Compose)

Postgres is published on **127.0.0.1:54320** (not 5432) so it never collides with a locally installed Postgres. Redis is published on **127.0.0.1:6379**. Both stay on localhost.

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

### Demo accounts

| Store ID | Users |
| --- | --- |
| `drapeo` | `admin@drapeo.demo`, `agent@drapeo.demo`, `customer@drapeo.demo`, `customer2@drapeo.demo`, `customer3@drapeo.demo` |
| `saanjh` | `admin@saanjh.demo`, `agent@saanjh.demo`, `customer@saanjh.demo`, `customer2@saanjh.demo`, `customer3@saanjh.demo` |

### Demo data

Each store gets a public widget key; Drapeo's widget allows the local demo page (`http://localhost:8080` and `http://127.0.0.1:8080`) and Saanjh's allows no sites. Each store gets 30 products with size and colour variants (some sold out) and 20 orders spread over its three customers. The orders cover every status, and each customer has orders delivered 5 and 30 days ago. Each store also gets four policy documents from `backend/app/db/policies/` (return and exchange, refund, shipping, size guide), which are queued for the worker to process. The seed matches rows by store ID, email, SKU, order number and document title, so running it again only adds what is missing. The one thing it changes is a policy whose file in `backend/app/db/policies/` was edited: the store's document with that title (the oldest, if there are several) gets the new text in place, keeping its ID, and is queued for processing again. Its old chunks keep answering until the worker swaps in the new ones. If the new text is already stored under another title, the seed stops with an error rather than create a duplicate.

## Run

```bash
make dev
```

This starts Postgres and Redis, applies migrations, then runs the API (`127.0.0.1:8000`), the Celery worker and the Next.js dev server (`localhost:3000`). Ctrl+C stops all three. The worker listens on the `celery` and `documents` queues with two processes; each process loads its own copy of the embedding model, and so does the API on its first chat question (about 4 seconds and 0.5 GB). Chat replies use the mock LLM until you set `LLM_PROVIDER=openai` (see [LLM](chat-and-retrieval.md#llm)). Unlike the API, the worker doesn't reload on code changes, so restart `make dev` (or `make worker`) after changing worker code.

- App: http://localhost:3000
- Health via the frontend proxy: http://localhost:3000/api/health and http://localhost:3000/api/ready
- Health direct: http://localhost:8000/health and http://localhost:8000/ready

The browser only calls `/api/*`; Next.js rewrites it to `BACKEND_URL` (default `http://localhost:8000`). `BACKEND_URL` is read at `next dev` start and at `next build`. `proxy.ts` also calls it directly, on each widget page load, for the widget's allowed sites.

### Widget demo

```bash
make widget-demo   # demo/widget/ on http://localhost:8080, alongside make dev
```

Open `http://localhost:8080/?key=<Drapeo's widget key>` (Admin → Widget). See [Chat widget](widget.md#local-demo).

Stop the containers with `make down`.

## Checks

```bash
make test       # backend pytest (separate *_test database) + Playwright e2e
make lint       # ruff check + ruff format --check + eslint + tsc --noEmit
make build      # next build
make migrate    # alembic upgrade head
make seed       # load the demo tenants (refuses when APP_ENV=production)
make loadtest   # 100 concurrent mock-LLM users on a separate *_load database
```

Run pieces directly:

```bash
cd backend && .venv/bin/pytest -q
cd backend && .venv/bin/ruff check .
cd frontend && npm run typecheck && npm run lint && npm run build
cd frontend && npm run test:e2e
```

CI ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)) runs the backend job (ruff and pytest against a pgvector Postgres and Redis) and the frontend job (typecheck, lint, build and Playwright) on every push.

## Tests

Backend tests refuse to run unless `TEST_DATABASE_URL` points at a database whose name ends in `_test` and differs from `DATABASE_URL`. The test database is created and migrated automatically, and each test runs inside a transaction that is rolled back. Rate-limit tests use `TEST_REDIS_URL` (default: Redis database 15). The suite flushes that database, so it refuses to run if `TEST_REDIS_URL` matches `REDIS_URL` or either Celery URL.

The suite forces `EMBEDDING_PROVIDER=fake`, `LLM_PROVIDER=mock` and a temporary `UPLOAD_DIR`, so it never downloads the model, calls an LLM or touches `uploads/`. Ingestion and retry tests run the real service and the Celery task (eagerly) with the fake embedder. Chat tests use a keyword embedder and scripted LLM providers to cover streaming, stop, retries, fallback, timeouts and permissions, including `NO_ANSWER` split at every position, one character at a time, cut off half-way or followed by an error, on both the document and the tools routes; scripted tool calls cover routing past the gate, the 4-call limit, follow-ups and arguments that try to name another customer or store. Eligibility has pure unit tests for day 14, day 15, the IST date boundary, innerwear and out-of-stock exchanges. Opt-in tests load the real model: one checks its dimension, 128-token limit and a Hindi question; the other checks every labelled chat question against the seeded policies (see [Choosing 0.37](chat-and-retrieval.md#how-an-answer-is-found)):

```bash
cd backend && RUN_MODEL_TESTS=1 .venv/bin/pytest -q tests/test_embeddings.py tests/test_retrieval_model.py
```

Ticket tests cover each trigger, the broker and the LLM failing, the one-open-ticket index, escalation, composite foreign keys across stores, permissions (customers, other stores, assignees from another store), version conflicts, two agents replying, the inbox filters and pages, and what the customer sees. A migration test downgrades to the previous revision, adds a waiting handoff and an old-style ticket, upgrades and checks the backfill.

Return and exchange tests are described in [Returns and exchanges](actions.md#tests). The concurrency tests in `tests/test_action_concurrency.py` commit their data and send overlapping HTTP requests through the real session dependency, holding a row lock from another connection until every request is waiting on it, and delete what they created afterwards.

Playwright mocks the API, including the event stream; one test replaces `fetch` with a stream that stays open so Stop can be tested mid-reply. Polling tests use Playwright's fake clock. Browser routes can't reach `proxy.ts`, which calls the backend from the Next.js server, so Playwright also starts `e2e/mock-backend.mjs` on port 3101 (two widget keys) and runs its own `next dev` on port 3100 with `NEXT_DIST_DIR=.next-e2e`, so it doesn't collide with a `make dev` server on 3000. The embed tests load fake store sites (`shop.example`, `evil.example`) that fetch from localhost, so they turn off Chrome's private network checks for that file only.

Widget, metrics and client-IP tests are described in [Chat widget](widget.md#tests) and [Admin dashboard](metrics.md#tests).

## New migration

```bash
cd backend && .venv/bin/alembic revision --autogenerate -m "describe change"
```

`tests/test_database.py::test_models_match_migrations` fails if models and migrations drift apart.
