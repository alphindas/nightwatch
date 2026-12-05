"""Hide things that look like secrets in text, before an agent sees it or it is saved.

Deploy settings are also hidden by their name (see telemetry.py). Log lines and error
messages are free text, so this goes by shape. It cannot catch every secret: one with no
known shape and nothing next to it saying what it is gets through.
"""

import re

HIDDEN = "(hidden)"
# A field or setting with such a name holds a secret.
SECRET_NAME = re.compile(
    r"(^|[_-])(token|key|secret|password|passwd|authorization)$", re.IGNORECASE
)

# Whole values that are secrets wherever they appear.
SHAPES = [
    re.compile(r"\bgsk_[A-Za-z0-9]{8,}"),  # Groq
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"),  # Google
    re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),  # AWS key id
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),  # JWT
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),  # long hex, such as the lab's admin token
]
NAMES = r"(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|authorization)"
# Text that says what follows is a secret: keep the words, hide the value.
AFTER = [
    re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(rf"""(?i)({NAMES}["']?\s*[=:]\s*["']?(?!bearer\b))[^\s"',;&(){{}}]{{4,}}"""),
    # "the token is abc123": only if the value has a digit, so plain English survives
    re.compile(rf"(?i)({NAMES}\s+is\s+)(?=[^\s]*\d)[^\s\"',;]{{6,}}"),
    re.compile(r"(://[^/\s:@]+:)[^/\s@]+(?=@)"),  # password inside a URL
]


def mask_text(text: str) -> str:
    for pattern in AFTER:
        text = pattern.sub(rf"\g<1>{HIDDEN}", text)
    for pattern in SHAPES:
        text = pattern.sub(HIDDEN, text)
    return text


def mask(value):
    """The same value with secrets hidden, however deeply they are nested."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        return {
            key: HIDDEN if SECRET_NAME.search(str(key)) and item else mask(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [mask(item) for item in value]
    return value
