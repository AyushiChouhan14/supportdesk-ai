# SupportDesk AI: Specification

## Product
AI customer support for a Myntra-style fashion store. Demo store: Drapeo.
- Customers ask about orders, returns and refunds in English, Hindi or Hinglish.
- AI answers policy questions from documents with citations, and order
questions through database tools.
- Agents handle tickets and approve or reject refunds.
- Admins upload documents and view cost, speed and escalations.
Refunds are simulated. No real money moves.

## Architecture
Next.js -> FastAPI -> PostgreSQL + pgvector
3 / 9
FastAPI -> Redis -> Celery worker (document ingestion)
FastAPI -> LLM provider (with fallback)

## Tables
All tables except tenants have tenant_id.
- tenants: id, name, slug, widget_key
- users: id, tenant_id, email, password_hash, role
- products: id, tenant_id, name, category, price_paise
- product_variants: id, tenant_id, product_id, size, colour, stock
- orders: id, tenant_id, customer_id, status, total_paise, delivered_at
- order_items: id, tenant_id, order_id, variant_id, quantity, price_paise
- documents: id, tenant_id, title, status, content_hash
- chunks: id, tenant_id, document_id, content, embedding
- conversations: id, tenant_id, customer_id
- messages: id, tenant_id, conversation_id, sender, content, sources
- tickets: id, tenant_id, conversation_id, status, priority, category,
suggested_reply, assigned_to, version
- action_requests: id, tenant_id, order_item_id, type, status, approved_by,
idempotency_key
- audit_logs: id, tenant_id, actor_id, action, details, created_at
- llm_usage: id, tenant_id, conversation_id, tokens, latency_ms, created_at
- feedback: id, tenant_id, message_id, rating

## API routes
- Auth: POST /auth/register-tenant, /auth/register, /auth/login,
/auth/refresh, /auth/logout; GET /auth/me
- Store: GET /products, /orders, /orders/{id}
- Documents: POST, GET, DELETE /documents
- Chat: POST /conversations, /conversations/{id}/messages (streaming)
- Tickets: GET /tickets, PATCH /tickets/{id}, POST /tickets/{id}/reply
- Actions: GET /actions, POST /actions/{id}/approve, /actions/{id}/reject
- Admin: GET /admin/metrics

## Return policy
- Returns allowed within 14 days of delivery.
- Innerwear is not returnable.
- Exchange needs the new size in stock.
- Every refund needs agent approval.
