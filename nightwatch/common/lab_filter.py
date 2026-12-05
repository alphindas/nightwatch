"""Hide the chaos lab from the agents.

If an agent can read "/admin/chaos" in a request log or "CHAOS_" anywhere, it is reading
the answer instead of investigating, and every eval score would be worthless. This is the
one place that decides what is hidden. Telemetry applies it to everything it returns.
"""

from urllib.parse import unquote

# One word covers "/admin/chaos", "CHAOS_..." and any other mention.
HIDDEN_WORD = "chaos"


def mentions_lab(value: object) -> bool:
    """True if the word appears anywhere inside the value, in any letter case."""
    if isinstance(value, str):
        return HIDDEN_WORD in unquote(value).lower()  # unquote catches %63haos
    if isinstance(value, dict):
        return any(mentions_lab(key) or mentions_lab(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(mentions_lab(item) for item in value)
    return False
