# Admin dashboard

[Back to README](../README.md)

Admins see how the assistant is doing at `/admin`: questions, escalations, reply speed, tokens, estimated cost, feedback and the outcome of return and exchange requests. Every number is counted from stored rows for the admin's own store; nothing is sampled or made up.

## Range

Quick ranges (today, 7, 30 or 90 days) or a custom range, kept in the URL (`?range=7d` or `?start=2026-12-01&end=2026-12-15`). Dates are store days in India time, both ends included; the API turns them into a half-open UTC range `[start 00:00 IST, end + 1 day 00:00 IST)`. The default is the last 30 days and the longest range is 92 days. A start after the end, or a longer range, is 422 (the form says so before sending).

## What's counted

| Number | From |
| --- | --- |
| Questions | Customer messages created in the range, split into signed-in customers and widget guests |
| How replies went | Assistant replies in the range by evidence: answered from documents, from order data, small talk, not found, guests asked to sign in, offered a person instead of acting (`needs_person`), stopped, failed |
| Escalation rate | Of the conversations with a question in the range, the share that got a ticket in the range. Tickets per day counts every ticket opened that day |
| Reply time p50 and p95 | `percentile_cont` over finished chat replies (`llm_usage`, status `ok`): the whole reply, and the wait for its first word |
| Tokens | Prompt and completion tokens from `llm_usage`, split into chat replies, ticket suggestions and guest replies. Rows whose counts were estimated (the provider sent no usage, e.g. a stopped reply) are counted separately |
| Estimated cost | `prompt × input price + completion × output price`, from `LLM_INPUT_PRICE_PAISE_PER_MILLION` and `LLM_OUTPUT_PRICE_PAISE_PER_MILLION`, rounded to paise. With either price unset, no estimate is shown |
| Satisfaction | Thumbs up and down whose last change was in the range: `up / (up + down)` |
| Requests | Return and exchange requests made in the range by their current status, and the approved returns' (simulated) refunds in paise |
| Guest budget today | Guest reply tokens stored today (India time) against `WIDGET_GUEST_DAILY_TOKEN_BUDGET` |

Days with no activity are returned as zeros, so charts have no gaps; a day with no finished replies has no p50 or p95.

## Screen

Stat cards, four charts (questions per day split by guests, reply time p50 and p95, tokens per day, tickets per day), the reply and request breakdowns, and the daily numbers as a table under the charts. Each chart has a text summary for screen readers, and the table carries the same data. Loading, empty ("No activity in this range") and error states with retry. Charts use recharts.

## API

`GET /admin/metrics?start=YYYY-MM-DD&end=YYYY-MM-DD` (both optional). Admins only: customers and agents get 403, guest tokens and anonymous requests 401. The store always comes from the token; a `tenant_id` parameter is ignored. `Cache-Control: private, no-store`.

The queries live in `app/repositories/metrics.py`; each filters by `tenant_id` and the range. New indexes support them: customer messages by store and time (partial), feedback by store and update time.

## Tests

`tests/test_admin_metrics.py` builds rows at fixed times on both sides of IST midnight, for this store and (doubled) for another, and checks every number: questions and the guest split, each reply kind, the escalation rate, p50 and p95 (latencies 100 to 1000 ms give 550 and 955), tokens and estimated rows, cost with and without prices, feedback, request outcomes and refunds, the daily series in store days, an empty range, the default 30 days, range validation, the guest budget used today, and 401 or 403 for everyone but admins. Playwright (`e2e/admin.spec.ts`) covers the cards, charts and table, quick and custom ranges, invalid ranges, and the loading, empty and error states.
