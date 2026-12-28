# Returns, exchanges and refunds

[Back to README](../README.md)

A customer can ask in chat to return an item or exchange it for another size. The assistant only offers a request; the customer sends it with Confirm, and an agent or admin approves or rejects it at `/agent/requests`. **Refunds are simulated:** an approved return records the amount and tells the customer, but no money moves.

## Flow

1. **The assistant proposes.** When the customer clearly wants to go ahead ("I want to return item 1 of DRP-10001", "item 2 exchange karna hai size L"), the model calls the fourth order tool, `propose_return_or_exchange(order_number, item_number, request, new_size?)`. Like the other tools it's scoped to the signed-in customer by the `ToolContext`, and its argument model forbids extra fields. Code runs the same eligibility check as `check_return_eligibility` (see [How eligibility is decided](order-tools.md)). Only if the item is eligible, and has no open request, does code build the proposal from the database (product, size, colour, quantity, refund from the order line, new size variant, last return date). The proposal is saved on the assistant message (`messages.proposal`), and only on a completed reply answered with the tools. The model never sees or writes the proposal itself; it's told to ask the customer to press Confirm and never to say a request was sent, approved or refunded.
2. **The customer confirms.** The chat shows a card with the details and a "Confirm return" or "Confirm exchange" button. Pressing it calls `POST /actions` with `{"message_id": …}` and an `Idempotency-Key` header. Nothing is requested before this. The server reloads the customer's own message and proposal, checks eligibility again at the current time and inserts a `pending` request.
3. **An agent decides.** Agents and admins see pending requests oldest first, with the customer, order, whether it was asked for in time, the refund or the new size and its stock. Approve or Reject (with an optional reason for the customer). The decision is posted in the customer's chat as a "Support team" message, and the card shows its status. While a request is pending, the chat polls every 5 seconds.

## Rules

- **Who can do what.** Only customers create requests, and only from their own assistant messages (another customer's message is 404). Only agents and admins list, approve or reject; a customer calling the approve or reject API gets 403, and another store's request is 404. The store, customer and agent always come from the verified token; a `tenant_id`, `customer_id` or `status` in the body is rejected.
- **The model can't request, approve or refund.** No tool has a status, approve or refund field, and a proposal from the model's arguments alone can't be confirmed: the stored proposal is rebuilt and checked by code, then checked again at Confirm and again at approval. It can't claim to have done so either: a reply saying a request was sent, approved or refunded when code didn't do it is replaced before it's shown (see [Action claims](chat-and-retrieval.md#action-claims)).
- **Idempotency.** `Idempotency-Key` is required: 16 to 128 letters, digits, `-` or `_` (the app sends a UUID and keeps it per message, so retries reuse it). A unique constraint on `(tenant_id, requested_by, idempotency_key)` and `INSERT … ON CONFLICT DO NOTHING` make a double click or a retry return the same request with 200 instead of 201. The same key on a different message is 422.
- **One active request per item.** A partial unique index on `(tenant_id, order_item_id) WHERE status IN ('pending', 'approved')` enforces it in the database, so two requests racing for the same item create one; the other gets 409 "There is already an open request for this item". After a rejection the customer can ask again; after an approval they can't.
- **Approval rechecks under locks.** Approve locks, in this order, the request, the order item and its order, then the new size variant (`SELECT … FOR UPDATE`). It runs the eligibility check again with `now = requested_at`: **the 14-day window is judged by when the customer asked, not when the agent approves**, so a request made on day 14 can still be approved on day 20. Everything else (order delivered, not innerwear, same product and colour, in stock) is checked as it is now. A failed check is 409 with the reason, and the request stays pending for the agent to reject.
- **Exchanges never oversell.** Approving an exchange takes the stock with `UPDATE product_variants SET stock = stock - :q WHERE stock >= :q RETURNING stock`, under the variant lock. Two exchanges for the last item approve one; the other gets 409 "The new size is out of stock". Returns don't change stock (the refund is simulated and nothing is restocked).
- **Decisions are final.** Approving an approved request or rejecting a rejected one is a no-op that returns the current state (a double click is safe); rejecting an approved request or approving a rejected one is 409. Approve and reject racing on the same request decide it once.
- **Audit log.** Every state change writes an `audit_logs` row in the same transaction: `action_request.created`, `action_request.approved` (with the refund in paise and `refund_simulated: true`, or the size change and stock before and after) and `action_request.rejected` (whether a reason was given; the reason itself is on the request). Each row keeps the actor's id and role at the time. No-op repeats write nothing. Audit rows survive the actor's account or the request being deleted (only the link is cleared). Server logs carry ids and the action only, never message text.
- **Money and time.** Refunds are integer paise from the order line (`price_paise × quantity`), fixed when the request is made. Times are UTC; the window's last day is shown in India time, as for the other tools.

## Endpoints

| Method and path | Who | Notes |
| --- | --- | --- |
| `POST /actions` | customer | `{"message_id"}` plus `Idempotency-Key`. 201 created, 200 replayed, 404 not your message, 409 already requested, 422 nothing to confirm, ineligible or bad key |
| `GET /actions` | agent, admin | `status` (default `pending`), `type`, `limit` (max 50), `offset` |
| `GET /actions/{id}` | agent, admin | The request with its audit history |
| `POST /actions/{id}/approve` | agent, admin | 200 approved (or already approved), 409 rejected, no longer eligible or out of stock |
| `POST /actions/{id}/reject` | agent, admin | `{"note"}` optional, up to 500 characters. 200 rejected (or already rejected), 409 approved |

Responses are `Cache-Control: no-store`. The chat's `GET /conversations/{id}` returns each message's `proposal` and `action` (status and reason only, never the agent's name), and `action_pending` on the conversation.

## Database

`action_requests` links to the order item, the customer, the deciding agent, the new size variant, the conversation and the proposal message through composite `(tenant_id, …)` foreign keys, so nothing can point into another store. Checks keep the row consistent: an exchange has a new variant and no refund, a return has a refund, `decided_at` is set exactly when the request isn't pending, and only rejections have a note. `messages.proposal` is allowed only on completed assistant replies. The migration (`a1c7e4b9d206`) replaces the empty placeholder `action_requests` and `audit_logs` tables from the first phase, and refuses to run (in either direction) if they hold rows.

## Tests

`tests/test_actions.py` covers proposals, Confirm (double click, reused and missing keys, repeated requests, a new request after a rejection, eligibility rechecked at Confirm), permissions (customers calling approve, other customers, other stores, body fields), approval (simulated refund, stock taken once, sold out, the window judged at request time, eligibility rechecked), rejection, the queue and the database constraints. `tests/test_action_concurrency.py` runs real concurrent HTTP requests against committed data, holding row locks so they overlap: double clicks, two requests for one item, concurrent approvals, two exchanges for the last item in stock, a stampede of exchanges, approve racing reject, and a customer racing the approve API. `tests/test_action_migration.py` checks the migration's guards and round trip. Playwright (`e2e/actions.spec.ts`) covers the card, double clicks, retries reusing the key, refused requests, polling, and the agent queue's filters, approve, reject, and its loading, empty and error states.
