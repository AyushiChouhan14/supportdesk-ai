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
SupportDesk AI answers policy questions only from the store's own documents, with citations, and checks the customer's orders through scoped tools, while code (not the model) decides return eligibility. Returns and exchanges are sent only when the customer presses Confirm, and a person approves them.
When it isn't sure, a lookup fails or the customer asks for a person, it opens a ticket for a human agent, who edits an AI-drafted reply before sending it.

## Screenshots

<p align="center">
  <img src="docs/images/chat.png" alt="Customer chat: a cited answer about innerwear returns with its policy source open, and an order question in Hinglish answered from the customer's orders" width="900">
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

All screenshots come from the running app with the seeded demo store, Drapeo, and the built-in mock LLM.

## Features

These are built and tested today.

| Feature | What it does |
| --- | --- |
| Cited policy answers | Answers from the store's uploaded policies with numbered citations that open the source passage. Below a similarity threshold, or when the model says the sources don't answer, it says so and offers a person instead of guessing. [Details](docs/chat-and-retrieval.md) |
| English, Hindi and Hinglish | Replies in the customer's language. Hybrid search (vector, full-text and a Hinglish glossary) finds English policies for romanized Hindi questions. |
| Order lookups | Read-only tools (list orders, order status, return eligibility) scoped to the signed-in customer, with at most 4 tool calls per message. [Details](docs/order-tools.md) |
| Return rules in code | The 14-day window (counted in India time), the innerwear rule and exchange stock checks are decided by code. The model only explains the result and can't approve refunds. |
| Returns and exchanges | The assistant offers a return or size exchange; nothing is sent until the customer presses Confirm. Agents approve or reject from a queue. Approval rechecks eligibility under row locks (the window judged by when the customer asked), never oversells an exchange size, and writes an audit log. Idempotency keys make double clicks safe, and the database allows one open request per item. Refunds are simulated. [Details](docs/actions.md) |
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
| [Deployment](docs/deployment.md) | The production Docker stack, a local trial of that stack, client IPs behind proxies, S3 uploads, security headers, budgets and limits, demo mode, sizing |
| [Hosting options](docs/hosting.md) | Where it fits, with each host's current limits and the embedding model's memory |
| [Specification](docs/SPEC.md) and [agent rules](AGENTS.md) | The product spec and the project's non-negotiable rules |

## Planned

From the [specification](docs/SPEC.md), not built yet:

- **Production hardening.** The items under "Still to do" in [Deployment](docs/deployment.md).
