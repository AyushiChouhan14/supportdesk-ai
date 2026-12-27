from enum import StrEnum

MAX_MESSAGE_CHARS = 2000


class Sender(StrEnum):
    CUSTOMER = "customer"
    ASSISTANT = "assistant"


class MessageStatus(StrEnum):
    COMPLETE = "complete"
    STOPPED = "stopped"
    FAILED = "failed"


class Evidence(StrEnum):
    STRONG = "strong"
    WEAK = "weak"
    # Greetings and thanks: nothing to look up.
    NONE = "none"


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
