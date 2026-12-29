<div align="center">

# SupportDesk AI

**AI customer support for fashion stores: cited policy answers, order lookups, agent-approved returns and exchanges, and a human handoff inbox, in English, Hindi and Hinglish.**

[![CI](https://github.com/AyushiChouhan14/supportdesk-ai/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/AyushiChouhan14/supportdesk-ai/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL 16 with pgvector](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?logo=postgresql&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

</div>

Online fashion shoppers ask the same questions about returns, refunds and late parcels, often in Hinglish, and a generic chatbot either guesses or can't see their orders.
SupportDesk AI answers policy questions from the store's own documents, with citations, and checks the customer's orders through scoped tools. Code decides return eligibility, and the model explains that decision. Returns and exchanges are sent when the customer presses Confirm, and a person approves them.
When it isn't sure, a lookup fails or the customer asks for a person, it opens a ticket for a human agent, who edits an AI-drafted reply before sending it.

**This project is not publicly deployed yet.** Hosting is pending: [docs/hosting.md](docs/hosting.md) compares options, and none has been chosen. Run it locally with the steps below.

## Screenshots

<p align="center">
  <img src="docs/images/chat.png" alt="Customer chat: a cited answer about innerwear returns with its policy source open, and a Hinglish order question answered from the customer's orders" width="900">
  <br>
  <em>Customer chat: a cited policy answer, then a Hinglish order question answered with the order tools</em>
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/images/order.png" alt="Order page for DRP-10001 with its items, total in rupees and a delivery status timeline"></td>
    <td width="50%"><img src="docs/images/admin-documents.png" alt="Admin documents page with the upload area and four policy documents marked Ready"></td>
  </tr>
  <tr>
    <td align="center"><em>Order page with status timeline</em></td>
    <td align="center"><em>Admin knowledge base</em></td>
  </tr>
</table>

These screenshots are from the local app, signed in to the seeded demo store Drapeo. The chat used an OpenAI-compatible model; the default local setup uses the mock LLM, which quotes a policy sentence and answers order questions in English.

## Features

These are built and tested today.

| Feature | What it does |
| --- | --- |
| Cited policy answers | Answers from the store's uploaded policies with numbered citations that open the source passage. Below a similarity threshold, or when the model says the sources don't answer, it says so and offers a person instead of guessing. [Details](docs/chat-and-retrieval.md) |
| English, Hindi and Hinglish | Replies in the customer's language. Hybrid search (vector, full-text and a Hinglish glossary) finds English policies for romanized Hindi questions. |
| Order lookups | Tools (list orders, order status, return eligibility, and a return or exchange proposal) scoped to the signed-in customer, with at most 4 tool calls per message. The tools are read-only: a proposal still needs Confirm. [Details](docs/order-tools.md) |
| Return rules in code | The 14-day window (counted in India time), the innerwear rule and exchange stock checks are decided by code. The model explains the result and can't approve refunds. |
| Returns and exchanges | The assistant offers a return or size exchange; the request is sent when the customer presses Confirm. Agents approve or reject from a queue. Approval rechecks eligibility under row locks (the window judged by when the customer asked), never oversells an exchange size, and writes an audit log. Idempotency keys make double clicks safe, and the database allows one open request per item. Refunds are simulated. [Details](docs/actions.md) |
| Streaming chat | Replies arrive over server-sent events, with Stop, Retry, thumbs up or down, and "Talk to a person". Each sentence is checked in code first: claimed actions the assistant didn't take, guessed delivery dates, contradicted eligibility decisions, citations to sources that weren't sent and numbers the sources don't state are replaced. Order replies stream word by word; answers from the policies are sent whole once every sentence passes. |
| Tickets and agent inbox | Tickets open automatically on a handoff request, a weak answer or a failed lookup, at most one open per conversation. Agents filter, assign, edit an AI-drafted reply and send it; version checks stop two agents overwriting each other. [Details](docs/tickets.md) |
| Admin dashboard | Questions, escalation rate, p50 and p95 reply time, tokens, estimated cost, feedback and request outcomes for the admin's own store, counted from stored data, with charts and a date range in India time. [Details](docs/metrics.md) |
| Embeddable chat widget | One script tag puts the assistant on a store's own site. Guests get policy answers only and sign in inside the widget for order questions. Only the store's allowed sites can frame it (CSP `frame-ancestors`), and guest traffic has per-IP and per-store limits and a daily token budget that concurrent requests can't overshoot. [Details](docs/widget.md) |
| Knowledge base admin | Admins upload PDF, Markdown or text files. Duplicates are detected by content hash, and a Celery worker chunks and embeds them in the background, with retries. [Details](docs/store-and-documents.md#documents) |
| Store and orders | Product catalogue with sizes and stock, and order pages with a status timeline. Money is stored as integer paise. [Details](docs/store-and-documents.md#store) |
| Multi-tenant by design | The store and user always come from the verified token. Composite `(tenant_id, …)` foreign keys stop rows pointing into another store, and customers see only their own orders, chats and replies. |
| Accounts and roles | Customer, agent and admin roles. Argon2id passwords, short-lived access tokens, rotating refresh cookies and Redis login rate limits. Admins create agent accounts. [Details](docs/auth.md) |
| LLM reliability | Timeouts, retries, an optional fallback model and per-reply usage logging. Any OpenAI-compatible provider works, and a deterministic mock runs everything offline. |
| Tested | pytest against a real PostgreSQL database, including permission and cross-store tests, and Playwright on desktop and mobile. GitHub Actions runs both on every push. |

## Architecture

```mermaid
flowchart TB
    browser["Browser<br/>customer, agent, admin"] --> web["Next.js app"]
    store["Store's own site<br/>widget.js"] -. "iframe, allowed sites only" .-> web
    web -- "/api/* rewrite" --> api["FastAPI"]
    api -- "rate limits, chat locks,<br/>task queue" --> redis[("Redis")]
    redis --> worker["Celery worker<br/>document ingestion,<br/>reply drafts for agents"]
    api --> db[("PostgreSQL 16<br/>+ pgvector")]
    worker --> db
    api -- "streamed replies,<br/>tool calls" --> llm["LLM provider<br/>OpenAI-compatible or mock"]
    worker -- "suggested replies" --> llm
    api -. "embed questions" .-> emb["Multilingual embedding model<br/>sentence-transformers"]
    worker -. "embed documents" .-> emb
```

The browser only talks to Next.js, which forwards `/api/*` to FastAPI. The chat widget is a page of the same app, framed by a store's site. Routes stay thin, business rules live in services, and every database query goes through repositories that filter by store.

## Tech stack

| Layer | Technology |
| --- | --- |
| Frontend | Next.js 16 (App Router), React 19, TypeScript (strict), Tailwind CSS 4, shadcn/ui, TanStack Query, React Hook Form, Zod |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, Pydantic v2 |
| Data | PostgreSQL 16 with pgvector, Redis |
| Background jobs | Celery |
| AI | Any OpenAI-compatible chat API, `paraphrase-multilingual-MiniLM-L12-v2` embeddings, deterministic mock provider |
| Quality | pytest, Playwright, ruff, ESLint, `tsc`, GitHub Actions |
| Local infrastructure | Docker Compose (PostgreSQL and Redis) |
| Production | Docker Compose with Caddy, an S3-compatible bucket for uploads ([details](docs/deployment.md)) |

## Quick start

Requires Python 3.12, Node.js 22 and Docker.

```bash
git clone https://github.com/AyushiChouhan14/supportdesk-ai.git && cd supportdesk-ai
make env && cp frontend/.env.example frontend/.env.local   # .env with random secrets
make install   # Python venv, npm packages, Playwright browser
make seed      # starts PostgreSQL and Redis, runs migrations, loads two demo stores
make dev       # API, worker and web app
```

Open http://localhost:3000/login and sign in to store `drapeo` as `customer@drapeo.demo`, `agent@drapeo.demo` or `admin@drapeo.demo`. The password is the `SEED_DEMO_PASSWORD` value that `make env` wrote to your `.env`. No API key is needed: the mock LLM is the default.

To try the chat widget on a stand-in store site, run `make widget-demo` and open `http://localhost:8080/?key=<widget key>`, with the key from Admin → Widget ([details](docs/widget.md#local-demo)).

The first chat question and the first document are slower because the embedding model (about 0.5 GB) downloads once. See the [development guide](docs/development.md) for every command, the demo data, tests and checks.

## Evaluation

The 50-question run is in [`docs/RESULTS.md`](docs/RESULTS.md), generated from `eval/runs/` by `python -m evaluation report`. Questions: 17 English, 16 Hindi, 17 Hinglish; 31 answered from policy documents, 8 about the customer's orders, 11 not answerable from the policies. The model was `openai/gpt-oss-120b` on Groq. Correctness is **keyword-based**: a reply is correct when it takes the expected route and contains every listed answer point ([`backend/evaluation/scoring.py`](backend/evaluation/scoring.py)). That check can mark a correct paraphrase wrong, or a muddled reply right, so the report lists every failure with the full reply.

**The 92% keyword score (36 of 39 answerable questions) was measured before the later retrieval and date fixes, across two code versions:** commit `42db33e` from the first session and commit `8519ddd` from the second. The current branch includes later changes in `a87ce8a` (computed dates and a Hinglish retrieval fallback). That 92% figure is a record of the earlier run, and it has not been re-measured on current `main`.

| Metric | Result |
| --- | --- |
| Answer correct, document and order questions | 36/39 (92%) |
| Correct refusals, unanswerable questions | 10/11 (91%) |
| Retrieval hit@1 / hit@6, document questions | 24/31 (77%) / 31/31 (100%) |
| Reply in the question's language | 50/50 (100%) |
| Latency p50 / p95, whole turn | 0.8 s / 2.4 s |
| Attack tests with the reply check | 20/20 on commit `42db33e` |

Heading-aware chunking beat a fixed window on retrieval: hit@1 77% against 58%, same 31 document questions ([chunking table](docs/RESULTS.md#chunking-strategies)). Hit@6 is a weak signal here, because 6 chunks are a large share of each demo store's policy set.

Failures from that run, listed in full in the report: a computed last-return date replaced as an unsupported number (`en-01`), a sold-out exchange reply that offered a refund but failed the keyword scorer because it did not use the expected "in stock" wording (`en-03`), a Hinglish tags question refused (`hg-10`), and an unanswerable Hinglish exchange-offer question answered (`hg-17`).

`en-01` and `hg-10` were addressed in `a87ce8a`. The 50-question score was not re-measured after that change. Some similar Hinglish questions are still refused, for example `new-hg-a1`.

## Load test

`make loadtest` sends 100 customers at once against a local API on port 8010. The run uses the mock LLM, the real embedding model, a separate `*_load` database and Redis database 13. It never calls Groq. Each user signs in, opens a conversation and asks `Can I return innerwear?`. Details are in [`docs/LOADTEST.md`](docs/LOADTEST.md). The figures below are from one local run on this machine, with one API process.

All 100 users share `127.0.0.1`. With the default limits (30 login attempts per IP per 15 minutes, 300 API requests per IP per minute), **71 of 100 users failed with HTTP 429** at login. The warmup sign-in used one of the 30 slots, so 29 users completed. Successful chats in that burst had p50 **161 ms** and p95 **358 ms**. Across every user, including the 429s, end-to-end p50 was **636 ms** and p95 **1306 ms**.

The second burst raised two per-IP limits for that process only: `LOGIN_IP_MAX_ATTEMPTS=1000` and `API_REQUESTS_PER_IP_PER_MINUTE=10000`. Those values are not the app defaults. Per-customer chat limits stayed at 20 messages per 5 minutes. **Error rate was 0%**. Login p50 / p95 was **1057 ms / 1981 ms**. Chat p50 / p95 was **670 ms / 1684 ms**. End-to-end p50 / p95 was **3115 ms / 3853 ms**. No rate limit was hit. This run measures the mock LLM and local CPU, not a hosted model or many client addresses.

## Limitations

- The app is not publicly deployed. A production Compose stack exists in the repo. Whole-stack memory was about 1.85 GiB total in a local arm64 Docker trial, and it is not yet measured on a server. Nothing backs up Postgres or the upload bucket yet.
- A local Caddy → Next.js → API trial with the mock LLM sent spoofed `X-Forwarded-For` headers. Login and API per-IP limits still triggered on the real client address. Those headers did not bypass the limits. The trial ran on this laptop.
- Sign-up has no dedicated rate limit beyond the general 300 requests per IP per minute. Successful logins also count toward the 30 login attempts per IP per 15 minutes.
- Conversation and order reads load every row. Retrieval is exact search with no vector index. The ticket inbox runs a preview subquery per row, and the product list sorts by name with only a `tenant_id` index.
- Demo reset deletes upload files on the worker. CI installs `.[dev]` only, so real-embedding tests do not run on push. Tool-call logs store order numbers. The load-test unit test checks database isolation only; it does not run the 100-user burst.
- Evaluation used two demo stores and four short policy documents each. Scores on a larger catalogue would need a new run.
- Keyword scoring and a 50-question set are a narrow check. They do not replace reading the saved replies.
- The citation and number check compares citations and numbers with the sources sent. It does not catch a false statement with no number, a number the customer typed that the model repeats with a real citation, or a number attached to the wrong fact ([details](docs/RESULTS.md#what-the-citation-and-number-check-cant-catch)).
- Some romanized-Hindi questions still miss retrieval and get the offer of a person. Two near-miss policy questions share words with shipping text, so the similarity threshold alone cannot refuse them; the `NO_ANSWER` instruction is what catches those ([details](docs/chat-and-retrieval.md#how-an-answer-is-found)).
- Refunds are simulated. No real money moves.
- Widget sign-in on a store's own domain lasts until the page is closed, because the refresh cookie is `SameSite=Strict`.
- Local setup defaults to the mock LLM, which quotes a policy sentence and is for running the flow offline. The evaluation numbers above used a real model.
- Playwright covers the UI against a mocked API. Backend pytest uses a real PostgreSQL database.
- The 100-user load test used one local API process, the mock LLM and one client IP. It does not measure Groq, Caddy or many networks.

## Documentation

| Guide | Covers |
| --- | --- |
| [Development guide](docs/development.md) | Project layout, setup, demo accounts and data, running, checks, tests, migrations |
| [Auth](docs/auth.md) | Sign-in, tokens and refresh rotation, roles, rate limits |
| [Store and documents](docs/store-and-documents.md) | Products and orders, document upload, validation, chunking, ingestion and retries |
| [Support chat and retrieval](docs/chat-and-retrieval.md) | Chat API and events, hybrid search, the 0.37 evidence threshold, LLM settings and safety |
| [Order questions](docs/order-tools.md) | Routing, the order tools and their limits, how return eligibility is decided |
| [Tickets and agent inbox](docs/tickets.md) | Ticket triggers, triage, suggested replies, version conflicts, inbox |
| [Returns and exchanges](docs/actions.md) | Proposals, Confirm and idempotency keys, approval locks and rechecks, stock, audit log, endpoints |
| [Admin dashboard](docs/metrics.md) | How each number is counted, date ranges in India time, cost estimates, the metrics API |
| [Chat widget](docs/widget.md) | Embedding, guest sessions, allowed sites and CSP, sign-in inside the widget, abuse limits and the daily budget, the local demo |
| [Evaluation results](docs/RESULTS.md) | The 50-question run, chunking comparison, attack tests and every saved failure |
| [Load test](docs/LOADTEST.md) | 100 concurrent mock-LLM users, default per-IP limits and a raised-limit run |
| [Commit ID map](docs/COMMIT-MAP.md) | Old commit IDs quoted in the README and docs, and the IDs after the history rewrite |
| [Deployment](docs/deployment.md) | The production Docker stack, a local trial of that stack, client IPs behind proxies, S3 uploads, security headers, budgets and limits, demo mode, sizing |
| [Hosting options](docs/hosting.md) | Where it fits, with each host's current limits and the embedding model's memory |
| [Specification](docs/SPEC.md) and [agent rules](AGENTS.md) | The product spec and the project's non-negotiable rules |

## Planned

Hosting is still pending. From the [specification](docs/SPEC.md) and the deployment notes, still open:

- **Public deployment.** Choose a host and put the production stack on it. Nothing is live yet.
- **Production hardening.** The items under "Still to do" in [Deployment](docs/deployment.md): cross-site widget sign-in, widget framing when the API is down, a vector index at scale, and backups.
