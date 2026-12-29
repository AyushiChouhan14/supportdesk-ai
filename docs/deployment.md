# Deployment

[Back to README](../README.md)

How to run SupportDesk AI anywhere shared, and what each production setting protects. For where to host it and what that costs, see [Hosting options](hosting.md).

## The production stack

`docker-compose.prod.yml` runs the whole app behind one published port:

```mermaid
flowchart LR
    internet["Internet"] --> caddy["Caddy<br/>TLS, sets X-Forwarded-For"]
    caddy --> web["Next.js (standalone)<br/>pages, CSP, /api rewrite"]
    web --> api["FastAPI<br/>python -m app.server"]
    api --> redis[("Redis")]
    api --> db[("PostgreSQL 16 + pgvector")]
    api --> s3[("S3-compatible bucket")]
    worker["Celery worker"] --> redis
    worker --> db
    worker --> s3
    beat["Celery beat<br/>(demo profile)"] --> redis
```

```bash
cp .env.prod.example .env.prod          # then fill in every change-me
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm api python -m app.db.seed   # demo data only
```

- Only Caddy publishes ports. With `SITE_ADDRESS` set to a domain, Caddy gets and renews a certificate itself; `:80` serves plain HTTP.
- Every container is read-only with all Linux capabilities dropped and `no-new-privileges`, except where a service needs a few back. Postgres and Redis switch user at start-up. Redis also needs `CHOWN`, `DAC_OVERRIDE` and `FOWNER` so that, after the first start, its entrypoint can still read and chown `/data` once that directory is owned by the redis user. Both app images run as a non-root user.
- `migrate` runs `alembic upgrade head` once before the API and worker start.
- The backend image holds the embedding model at a pinned revision (`EMBEDDING_MODEL_REVISION`), with `HF_HUB_OFFLINE=1`, so nothing is fetched from Hugging Face at run time and vectors can't change silently. Changing the model means re-embedding every document.
- Interactive API docs (`/docs`, `/redoc`, `/openapi.json`) are off when `APP_ENV=production`.
- Add `--profile local-s3` to try the stack with an in-memory S3 server (moto) instead of a real bucket. It loses everything on restart, so never use it for real data.

## Local trial

`LLM_PROVIDER=mock` is refused when `APP_ENV=production`. To run this Compose stack on a laptop with no LLM provider, copy [`.env.prod.local-trial.example`](../.env.prod.local-trial.example) instead of `.env.prod`. That file sets `APP_ENV=development`, the mock LLM, local S3, plain HTTP on port 18080, and dummy-secret placeholders. Use a separate Compose project name so the trial volumes stay apart from a real production stack, and never put this file on a public host.

```bash
cp .env.prod.local-trial.example .env.prod.local-trial   # then replace every change-me
docker compose -p sdlocaltrial -f docker-compose.prod.yml \
  --env-file .env.prod.local-trial --profile local-s3 --profile demo up -d --build
docker compose -p sdlocaltrial -f docker-compose.prod.yml \
  --env-file .env.prod.local-trial --profile local-s3 --profile demo \
  run --rm api python -m app.db.seed
```

Open http://localhost:18080. Health is `/api/health` and `/api/ready`. Tear the trial down with the same `docker compose` arguments and `down -v`.

## Client IPs and rate limits

The per-IP limits (sign-in, widget sessions, guest messages and the general API limit) are only as good as the client address they count. In this stack:

1. **Caddy** overwrites `X-Forwarded-For` with the address that connected to it (`header_up X-Forwarded-For {remote_host}`), so whatever a client sent is discarded.
2. **Next.js** passes that header through its `/api` rewrite unchanged.
3. **The API** believes `X-Forwarded-For` only from addresses in `TRUSTED_PROXY_IPS`. Compose sets this to the Next.js container's fixed address (`WEB_IP`). The API then walks the header from the right and takes the first address that isn't a trusted proxy (`app/core/client_ip.py`).

The Compose network uses `APP_SUBNET` (default `172.30.80.0/24`). Docker assigns every container except Next.js an address from `APP_IP_RANGE` (default `172.30.80.128/25`). `WEB_IP` (default `172.30.80.10`) stays inside the subnet and outside that range, so a restart cannot give Next.js's address to another service. If you change the subnet, change `APP_IP_RANGE` and `WEB_IP` with it, and keep `WEB_IP` outside the automatic range.

Rules that keep this safe:

- uvicorn's own proxy-header handling is off (`app/server.py`). Left on, it believes the header from `127.0.0.1` and rewrites the client address before the app sees it.
- Never put a range that includes clients in `TRUSTED_PROXY_IPS`. Trusting Next.js alone is only safe because Caddy, in front of it, overwrites the header. If you put another load balancer in front, it must overwrite the header too, and its address goes in `TRUSTED_PROXY_IPS`.
- IPv4 addresses that Node writes as `::ffff:a.b.c.d` are unmapped first. IPv6 clients are counted per `/64`, because one subscriber usually owns a whole `/64`.
- If per-IP limits are dodged anyway, the per-store guest limit and the daily token budgets still cap spending.

Tested: unit tests for the resolver, a test against a real uvicorn server that a spoofed header from an untrusted peer is ignored, and per-client limits behind a trusted proxy. A local Compose trial with the mock LLM also sent spoofed `X-Forwarded-For` headers through Caddy. Login allowed 30 attempts and then returned 429, both with no spoofed header and with a new spoofed address on every request. The API limit likewise returned 429 on request 301. The spoofed headers did not bypass those per-IP limits.

## Uploads on separate hosts

With `STORAGE_BACKEND=s3` the API writes uploads to a bucket and the worker reads them from it, so the two can run on different machines. Any S3-compatible service works: AWS S3, Cloudflare R2, MinIO, Supabase Storage. Set `S3_ENDPOINT_URL` for anything but AWS, and `S3_FORCE_PATH_STYLE=true` where the provider needs it. `S3_KEY_PREFIX` lets several environments share one bucket.

If the bucket can't be reached, an upload is refused with 503 ("Uploads are temporarily unavailable. Try again.") and no document row is written. A worker that can't read a file retries the task. Back the bucket up with the database: a ready document's chunks survive without its file, but it can't be reprocessed.

`STORAGE_BACKEND=local` (the default for development) keeps files in `UPLOAD_DIR`, which only works when the API and worker share a disk.

The tests run the same storage contract against local disk and an S3 server (moto), including an upload through the API that a worker with its own S3 client then ingests.

## Security headers

| Where | Headers |
| --- | --- |
| Every page (Next.js) | A per-request Content-Security-Policy with a fresh nonce and `strict-dynamic` (no `unsafe-inline` scripts; `unsafe-eval` only in development), `frame-ancestors 'none'` plus `X-Frame-Options: DENY` except on widget pages, HSTS, `nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, a `Permissions-Policy` that turns off camera, microphone, location, payment and USB, and `Cross-Origin-Opener-Policy: same-origin` |
| Widget pages | The same, but `frame-ancestors` lists the store's allowed sites (see [Chat widget](widget.md)) |
| API responses | `default-src 'none'; frame-ancestors 'none'`, `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`, HSTS, and `Cache-Control: no-store` unless a route sets its own |

Styles allow `'unsafe-inline'`, because React renders `style` attributes that can't carry a nonce; scripts don't. Using the nonce means every page renders per request (no static pages). The Playwright suite checks the headers, that each response gets a new nonce, that pages run with no CSP violations, and that injected markup can't run script.

## Spending and abuse limits

All of these live in Redis. Days are India-time days.

| Setting | Default | What it does |
| --- | --- | --- |
| `LLM_DAILY_TOKEN_BUDGET` | blank (no cap) | Tokens per day across every store |
| `LLM_DAILY_TOKEN_BUDGET_PER_STORE` | blank (no cap) | Tokens per store per day: customer replies, guest replies and ticket drafts |
| `WIDGET_GUEST_DAILY_TOKEN_BUDGET` | 200000 | Tokens per store per day for widget guests, inside the store's budget |
| `API_REQUESTS_PER_IP_PER_MINUTE` | 300 | Requests per client per minute across the API, except `/health` and `/ready` |

Each reply reserves its worst case (`LLM_MAX_OUTPUT_TOKENS` plus a 4,000-token prompt allowance) against every budget that applies, all at once in one Redis script, so concurrent replies can't overshoot. When the reply ends, the reservation is settled to the tokens actually used. A refused reply tells the customer the assistant has reached today's limit and offers a ticket. If Redis is down, replies are refused (fail closed) and ticket drafts are skipped. The general per-IP limit fails open, so a Redis outage doesn't take the whole API down. A budget of `0` turns the assistant off for everything it covers; `API_REQUESTS_PER_IP_PER_MINUTE=0` turns that limit off.

Admins see today's store budget use on the dashboard.

## Demo mode

`DEMO_MODE=true` is for a public demo:

- No new stores, customers or agents. Everyone uses the seeded accounts, which the sign-in page lists with `SEED_DEMO_PASSWORD`. **That password becomes public**, so use one that guards nothing else.
- A banner on every page asks visitors not to enter real details.
- Each store holds at most `DEMO_MAX_DOCUMENTS_PER_STORE` documents and accepts `DEMO_UPLOADS_PER_STORE_PER_DAY` uploads a day.
- Every night at 03:00 India time, Celery beat runs a reset: it empties every table in one transaction, removes stores visitors created, reseeds the demo stores with the same ids and widget keys (so embedded widgets keep working), queues their documents for embedding, and then deletes the old upload files. Start the stack with `--profile demo` so the scheduler runs, and run exactly one beat.
- `python -m app.db.seed` refuses `APP_ENV=production` unless demo mode is on.

## Streaming

Chat replies are server-sent events. The API sends `Cache-Control: no-cache, no-transform` and `X-Accel-Buffering: no`, plus a comment line every 15 seconds while the model is quiet, so idle-timeout proxies don't cut a slow reply. Caddy flushes immediately (`flush_interval -1`). Any other proxy in front must not buffer `text/event-stream` or time out an open reply in under `LLM_TOTAL_TIMEOUT_SECONDS`.

## Sizing

Measured first on an Apple M4 Mac (16 GB) with the development virtualenv:

| Process | Peak memory |
| --- | --- |
| API process before the embedding model loads | about 175 MB |
| API process after loading the model and answering a question | about 960 MB |
| Embedding 64 long passages | about 1,030 MB |

A later local arm64 Docker trial of this Compose stack, with the mock LLM and local S3, used about 1.85 GiB total after the embedding model had loaded: API about 760 MiB, worker about 830 MiB after ingest (peak near 1.0 GiB while embedding), Next.js about 58 MiB. That trial ran on Docker Desktop beside other containers. Server memory is still unmeasured.

The API and the worker each load their own copy of the model. A maximum-size 5 MB text file took about 2 minutes to embed on a laptop CPU; the task's time limit is 10 minutes. Scale the `documents` queue separately from other tasks.

## Still to do

- **Cross-site widget sign-in.** The refresh cookie is `SameSite=Strict`, so a customer who signs in inside the widget on a store's own domain stays signed in only until the page is closed. Keeping them signed in across visits needs a partitioned (CHIPS) cookie or another way to hand over the session; see [Chat widget](widget.md).
- **The widget's framing check needs the backend.** `frontend/proxy.ts` calls the API on every widget page load to build `frame-ancestors`, with a 3-second timeout; if the API can't be reached, the widget is refused everywhere rather than allowed everywhere.
- **Vector index at scale.** Exact search per store is fine for thousands of chunks. Before adding an HNSW index, measure recall with store filtering (pgvector's iterative index scans, or a separate index per large store).
- **Backups.** Nothing in the stack backs up Postgres or the bucket yet.
