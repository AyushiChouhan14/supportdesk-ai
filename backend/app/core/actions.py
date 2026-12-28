"""Return and exchange requests (refunds are simulated: no money moves).

The assistant can only propose a request; it becomes a pending request when the customer
presses Confirm, and only an agent or admin can approve or reject it. Code decides
eligibility at every step; the LLM only explains.
"""

import re
from enum import StrEnum


class ActionType(StrEnum):
    RETURN = "return"  # the item goes back and its price is refunded (simulated)
    EXCHANGE = "exchange"  # the item goes back and another size of it is sent


class ActionStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


# One active request per order item: a pending one, or an approved one (the item is
# already being returned or exchanged). After a rejection the customer can ask again.
ACTIVE_STATUSES = (ActionStatus.PENDING, ActionStatus.APPROVED)


class AuditAction(StrEnum):
    REQUEST_CREATED = "action_request.created"
    REQUEST_APPROVED = "action_request.approved"
    REQUEST_REJECTED = "action_request.rejected"


IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
# Long enough for a UUID; only characters that are safe in logs and headers.
IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
MAX_DECISION_NOTE_CHARS = 500
