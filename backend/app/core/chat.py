from enum import StrEnum

MAX_MESSAGE_CHARS = 2000


class Sender(StrEnum):
    CUSTOMER = "customer"
    ASSISTANT = "assistant"
    # A support agent's reply, sent from a ticket. Only POST /tickets/{id}/reply writes these.
    AGENT = "agent"


class MessageStatus(StrEnum):
    COMPLETE = "complete"
    STOPPED = "stopped"
    FAILED = "failed"


class Evidence(StrEnum):
    STRONG = "strong"
    WEAK = "weak"
    # Greetings and thanks: nothing to look up.
    NONE = "none"
    # Answered from the customer's order data through tools, not from documents.
    TOOLS = "tools"
    # A widget guest asked about orders: they're asked to sign in, nothing is looked up.
    SIGN_IN = "sign_in"


class ConversationStatus(StrEnum):
    OPEN = "open"
    HANDOFF_REQUESTED = "handoff_requested"


class Language(StrEnum):
    ENGLISH = "en"
    HINDI = "hi"
    HINGLISH = "hinglish"


class Rating(StrEnum):
    UP = "up"
    DOWN = "down"


RATING_VALUES = {Rating.UP: 1, Rating.DOWN: -1}
