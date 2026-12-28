# Embeddable chat widget

[Back to README](../README.md)

A store can put the assistant on its own website with one script tag. Visitors chat as guests and get policy answers only; questions about their orders ask them to sign in inside the widget.

```html
<script src="https://YOUR-SUPPORTDESK-HOST/widget.js" data-widget-key="PUBLIC_WIDGET_KEY" async></script>
```

Admins find the key, the snippet and the allowed sites at **Admin → Widget** (`/admin/widget`).

## How it works

1. **The script** (`frontend/public/widget.js`, no dependencies) adds a chat button in the bottom-right corner. Pressing it opens an iframe on `/widget/<key>` of the SupportDesk app. Escape (inside the chat or on the page) or the close button closes it and returns focus to the button. The page and the frame only exchange one message, `supportdesk:close`, and the script ignores it unless it comes from its own frame and the app's origin.
2. **Only allowed sites can show it.** `frontend/proxy.ts` asks the backend for the key's allowed origins (`GET /widget/config/{key}`) and sends `Content-Security-Policy: frame-ancestors <origins>` with the widget page. The browser refuses to render the frame anywhere else. An unknown key, a store with no allowed origins or a backend error gives `frame-ancestors 'none'`. Every other page in the app sends `frame-ancestors 'none'` and `X-Frame-Options: DENY`. The origins are re-checked before they go into the header.
3. **Guests get a session, not an account.** The widget page calls `POST /widget/sessions` with the key and gets a guest token (2 hours by default). It's a JWT with `typ: "guest"`, a random guest id and the store id, and no role. The store comes only from the key on the server, never from the visitor. Access tokens are refused on the widget endpoints and guest tokens everywhere else, so a guest token opens no orders, tickets, requests or admin pages. The token lives in memory only: nothing is stored on the store's site, and closing the page ends the session.
4. **Guests get policy answers only.** Guest messages go through the same pipeline as customers' (retrieval, citations, the evidence threshold, the same prompt rules), with these differences, decided by code:
   - **No order tools.** The model is never offered them.
   - **Order questions ask for a sign-in.** A question the order router recognises ("where is my order DRP-10001", "mera order kahan hai") gets a fixed reply in the guest's language with `evidence: "sign_in"`. Nothing is looked up and the model isn't called.
   - **No tickets, handoffs, ratings or requests.** A weak answer says it couldn't find this and suggests signing in for order help, without opening a ticket.
   - Guest conversations have a `guest_id` instead of a `customer_id` (a check constraint requires exactly one) and are always `open`.
5. **Signing in inside the widget.** The sign-in form uses the store from the key (the visitor can't change it) and accepts customer accounts only: a staff account is signed out again and told to use a customer account. A signed-in customer of this store then chats as themselves, with order tools and requests, as in the main app. Staff, and customers of another store who are already signed in, are treated as guests. The guest chat isn't moved to the account.

The refresh cookie is `SameSite=Strict`, so a sign-in only survives a reload when the store's site and SupportDesk are the same site (as in the local demo). On a real cross-site embed, the browser doesn't send the cookie to the frame, and the sign-in lasts until the page is closed.

## Abuse limits

The widget key is public, so anyone can start a guest session. Every limit fails closed: if Redis is down, guests get 503 and can't chat.

| Limit | Default | Setting |
| --- | --- | --- |
| Guest sessions per IP | 20 per hour | `WIDGET_SESSIONS_PER_IP`, `WIDGET_SESSION_WINDOW_SECONDS` |
| Guest messages per IP | 10 per 5 minutes | `WIDGET_GUEST_MESSAGES_PER_IP`, `WIDGET_GUEST_WINDOW_SECONDS` |
| Guest messages per store, all IPs | 200 per 5 minutes | `WIDGET_GUEST_MESSAGES_PER_TENANT` |
| Guest tokens per store per day (India time) | 200,000 | `WIDGET_GUEST_DAILY_TOKEN_BUDGET` (0 turns guest chat off) |
| Guest session length | 2 hours | `WIDGET_SESSION_TTL_SECONDS` |

- **Per IP, then per store.** Per-IP limits can be dodged with many addresses, so the per-store limit caps what any number of clients can make one store spend. Refusals are 429 with `Retry-After` and a message the widget shows as written.
- **The daily budget can't be overshot.** Before the model is called, each guest message reserves the most a reply can cost (`LLM_MAX_OUTPUT_TOKENS` plus 4,000 for the prompt) with an atomic Redis script that refuses if the day's total would pass the budget. After the reply, the reservation is settled to the tokens actually used; a reply that never called the model (small talk, a sign-in reply, a refusal) gives it all back. So concurrent messages can't push the total past the budget. The day resets at midnight India time, which is when `Retry-After` points to. Signed-in customers aren't counted.
- **Client IPs.** `X-Forwarded-For` is only believed from `TRUSTED_PROXY_IPS`; see [Before deployment](deployment.md).

## Endpoints

| Method and path | Auth | Notes |
| --- | --- | --- |
| `GET /widget/config/{key}` | none | Store name, store ID and allowed origins. 404 unknown key, 422 malformed key |
| `POST /widget/sessions` | none | `{"widget_key"}`. 201 with a guest token; 429 per IP |
| `POST /widget/conversations` | guest | 201 new, or 200 with the guest's latest empty conversation |
| `GET /widget/conversations/{id}` | guest | The guest's own conversation only (404 otherwise) |
| `POST /widget/conversations/{id}/messages` | guest | Streams the reply (same events as the customer chat). 429 limits or budget, 503 Redis down |
| `POST /widget/conversations/{id}/retry` | guest | Replaces the latest reply, under the same limits |
| `GET /admin/widget` | admin | The key, allowed origins and the maximum (20) |
| `PUT /admin/widget` | admin | `{"allowed_origins": [...]}`; replaces the list |

Widget responses are `Cache-Control: private, no-store`.

### Allowed origins

Each entry must be `http(s)://host[:port]`: no path, query, wildcard, user name or password. Entries are lower-cased, a default port is dropped, and duplicates are removed. At most 20, enforced by the API and by a database check. They go straight into a CSP header, so anything else is refused with a message for the admin.

## Local demo

`make seed` allows `http://localhost:8080` and `http://127.0.0.1:8080` for Drapeo (and nothing for Saanjh, so its widget is refused everywhere). With `make dev` running:

```bash
make widget-demo   # serves demo/widget/ on http://localhost:8080
```

Open `http://localhost:8080/?key=<Drapeo's widget key>` (from Admin → Widget, signed in as `admin@drapeo.demo`). Add `&host=http://localhost:3000` if the app runs elsewhere. Try a policy question, then "where is my order DRP-10001?" and sign in as `customer@drapeo.demo`. Opening the same page with Saanjh's key shows the browser refusing the frame.

## Tests

- `tests/test_widget.py`: config and sessions; guest tokens refused on the customer, order, ticket, action, document and admin APIs and access tokens refused on the widget; expired, forged and orphaned guest tokens; guests and other stores unable to see each other's conversations; policy answers recorded as guest usage; order questions answered with a sign-in and no model call, tools or ticket; weak answers without tickets; retry; the session and message limits per IP (and a spoofed `X-Forwarded-For` ignored without a trusted proxy) and per store across IPs; the budget stopping replies before the model is called and settling to the tokens used; a zero budget; 12 concurrent reservations against room for 3; the India-time day; Redis down.
- `tests/test_admin_widget.py`: origin normalisation and the refused forms (paths, wildcards, credentials, CSP injection attempts), admin-only access, cross-store isolation and the config reflecting updates.
- `tests/test_client_ip.py`: the trusted-proxy rules, and the login limit with and without a trusted proxy.
- `tests/test_widget_migration.py`: the migration round trip, its downgrade guards, and the owner, guest-status, guest-usage and origin-count checks.
- Playwright (`e2e/widget.spec.ts`): guest answers without feedback buttons, the sign-in flow, staff refused, another store's customer treated as a guest, the budget and session-limit messages, unknown keys and config errors, the CSP headers, the embed script on an allowed site (keyboard open, Escape and close return focus) and the browser refusing the frame on another site. A small Node server (`e2e/mock-backend.mjs`) answers the config requests `proxy.ts` makes.
