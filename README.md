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
make seed                                  # Drapeo demo tenant
```

`make env` never overwrites an existing `.env`. Demo users are `admin@drapeo.demo`, `agent@drapeo.demo` and `customer@drapeo.demo`; their password is the `SEED_DEMO_PASSWORD` value in your `.env`.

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

Sign in at http://localhost:3000/login with the store ID `drapeo`, or create a customer account at http://localhost:3000/signup. Customers land on `/account`, agents on `/agent` and admins on `/admin`. Admins add agents at `/admin/agents`.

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

## Checks

```bash
make test       # backend pytest (separate *_test database) + Playwright e2e
make lint       # ruff check + ruff format --check + eslint + tsc --noEmit
make build      # next build
make migrate    # alembic upgrade head
make seed       # load the Drapeo demo tenant (refuses when APP_ENV=production)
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
