"""Control characters in text from people and models.

PostgreSQL text can't hold NUL at all (saving it raises), and the other C0 controls
have no meaning in a chat message. Tab, newline and carriage return are kept.
"""

import re

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_control_chars(text: str) -> str:
    return _CONTROL.sub("", text)


def reject_control_chars(value: str) -> str:
    """A Pydantic validator: refuses text with control characters, so the API answers 422
    instead of failing when it saves or looks the text up."""
    if _CONTROL.search(value):
        raise ValueError("Remove the control characters (such as NUL) from the text")
    return value
