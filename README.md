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
    workers/        Celery app
    llm/            LLM providers (later phase)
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
make install                               # backend venv, npm ci, Playwright Chromium
make migrate                               # starts db/redis, then alembic upgrade head
make seed                                  # two demo tenants with catalog and orders
```

`make env` never overwrites an existing `.env`. Every demo user's password is the `SEED_DEMO_PASSWORD` value in your `.env`.

| Store ID | Users |
| --- | --- |
| `drapeo` | `admin@drapeo.demo`, `agent@drapeo.demo`, `customer@drapeo.demo`, `customer2@drapeo.demo`, `customer3@drapeo.demo` |
| `saanjh` | `admin@saanjh.demo`, `agent@saanjh.demo`, `customer@saanjh.demo`, `customer2@saanjh.demo`, `customer3@saanjh.demo` |

Each store gets 30 products with size and colour variants (some sold out) and 20 orders spread over its three customers. The orders cover every status, and each customer has orders delivered 5 and 30 days ago. The seed matches rows by store ID, email, SKU and order number, so running it again only adds what is missing and never changes existing rows.

## Run

```bash
make dev
```

This starts Postgres and Redis, applies migrations, then runs the API (`127.0.0.1:8000`), the Celery worker and the Next.js dev server (`localhost:3000`). Ctrl+C stops all three.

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

## Before deployment

- **Per-IP login rate limit behind a proxy.** The per-IP limit keys on `request.client.host`. Behind the Next.js rewrite or a load balancer, that is the proxy's address, so all users share one bucket and a single noisy client can lock everyone out of sign-in. Before deploying, run uvicorn with `--proxy-headers --forwarded-allow-ips=<your proxy's IPs>` (never `*`), make sure the outermost proxy overwrites `X-Forwarded-For` instead of appending what the client sent, and add a test that a spoofed `X-Forwarded-For` from an untrusted peer is ignored.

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

## New migration

```bash
cd backend && .venv/bin/alembic revision --autogenerate -m "describe change"
```

`tests/test_database.py::test_models_match_migrations` fails if models and migrations drift apart.
