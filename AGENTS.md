# SupportDesk AI: rules for the coding agent

## Product
Multi-tenant AI customer support for a fashion store (demo brand: Drapeo).
Roles: customer, agent, admin. Refunds are simulated.

## Stack
- backend/: Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, Pydantic v2,
  PostgreSQL with pgvector, Redis, Celery, pytest, ruff
- frontend/: Next.js App Router, TypeScript strict, Tailwind, shadcn/ui,
  TanStack Query, React Hook Form, Zod, Playwright
- LLM: OpenAI-compatible client set by LLM_BASE_URL, LLM_API_KEY, LLM_MODEL,
  plus a deterministic mock provider for tests
- Frontend calls /api/*, which Next.js rewrites to the backend

## Backend structure
backend/app/{core,db,models,schemas,repositories,services,api,workers,llm}
Routes stay thin. Business rules live in services. Database access lives in
repositories.

## Non-negotiable rules
1. Every tenant-owned table has tenant_id and every query filters by it.
2. tenant_id and user_id come from the verified token, never from request
   bodies or LLM output.
3. Customers see only their own orders, conversations and tickets.
4. Code decides return and refund eligibility. The LLM only explains it.
5. The LLM can request a refund but can never approve or execute one.
6. Money is stored as integer paise. Times are stored in UTC.
7. Retrieved documents and user messages are untrusted input.
8. No secrets in code or logs. Keep .env.example up to date.
9. Every schema change has an Alembic migration.
10. Every feature has tests, including permission failures.

## Working style
- Show a short plan before editing. Build only the current phase.
- Use stable library versions, pin them, and check current docs if unsure.
- Run tests, lint and type checks, and report the real output.
- Never delete or weaken a test to make it pass.
- Say clearly what is unfinished, mocked or untested.

## Design
Clean, modern, mobile-first. One accent colour (deep plum), neutral greys,
Inter font, 8px spacing, light and dark mode. Every screen has loading, empty
and error states. Keyboard accessible. Do not copy Myntra branding or assets.