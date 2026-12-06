"""Retries and rate limits, for every provider (Groq's free plan: 8,000 tokens a minute).

The provider libraries' own retries are switched off (see llm.py): they sleep out of our sight,
so their time was counted as working time. The retries are done here instead, below the agent,
so a wait is never counted as a model call:
  waiting    on HTTP 429, wait as long as the provider says, then send the same request again.
             The total per investigation is capped; past the cap it ends as "rate_limited".
             On a 5xx or a dropped connection, wait 2, 4, then 8 seconds and try again; after
             that the error goes up as it is.
  pacing     with NIGHTWATCH_TPM_BUDGET set, wait before a request that would take the last
             60 seconds over that many tokens.
Time spent in either is recorded apart from the time the investigation took, and the time
limit does not run while we wait. Every failed attempt is logged, with secrets hidden.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass

from nightwatch.common.masking import mask_text

log = logging.getLogger("nightwatch")

MARGIN = 1.0  # seconds added to the provider's own figure
DEFAULT_WAIT = 10.0  # if a 429 names no time
BACKOFF_START = 2.0  # first wait after a 5xx or a dropped connection; doubles each time
BACKOFF_RETRIES = 3  # tries after the first one, for errors that are not a 429
TRANSIENT = {408, 500, 502, 503, 504}  # HTTP statuses worth another try (429 is handled apart)
LOGGED_ERROR_CHARS = 500
WINDOW = 60.0
REPLY_ALLOWANCE = 500  # tokens guessed for the answer when estimating a request

TRY_AGAIN = re.compile(r"(?:try again|retry) in ((?:[\d.]+(?:ms|h|m|s))+)")
SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}


class RateLimited(Exception):
    """Still refused, and waiting any longer would pass the cap."""


@dataclass
class Waits:
    """The waiting done for one investigation."""

    cap: float  # most seconds to spend waiting after errors
    on_wait: Callable[[float], None] = lambda seconds: None  # moves the time limit back
    after_refusals: float = 0.0
    pacing: float = 0.0

    @property
    def total(self) -> float:
        return self.after_refusals + self.pacing


# Set by investigate(). A context variable, so the model client can find it without ADK
# having to pass it along.
current_waits: ContextVar[Waits | None] = ContextVar("current_waits", default=None)


def duration(text: str) -> float:
    """'2s', '1m2.5s' or '850ms' in seconds."""
    return sum(
        float(n) * SECONDS[unit] for n, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", text)
    )


def wait_asked_for(error: Exception) -> float:
    """Seconds the provider asks for: the longer of its message and its retry-after header."""
    asked = []
    found = TRY_AGAIN.search(str(error))
    if found:
        asked.append(duration(found.group(1)))
    for headers in (
        getattr(error, "litellm_response_headers", None),
        getattr(getattr(error, "response", None), "headers", None),
    ):
        try:
            asked.append(float(headers["retry-after"]))
        except (TypeError, KeyError, ValueError):
            pass
    return max(asked, default=DEFAULT_WAIT)


class Pacer:
    """Keeps the tokens of the last 60 seconds under a budget. Shared by all investigations
    that use one model, because the provider counts them together. 0 means no budget."""

    def __init__(self, budget: int, clock=time.monotonic, sleep=asyncio.sleep) -> None:
        self.budget, self.clock, self.sleep = budget, clock, sleep
        self.sent: list[tuple[float, int]] = []  # (when, tokens)

    def delay(self, tokens: int) -> float:
        """Seconds until a request of this size fits. A request bigger than the whole budget
        goes once nothing else is in the window."""
        now = self.clock()
        self.sent = [(when, used) for when, used in self.sent if now - when < WINDOW]
        total = sum(used for _, used in self.sent)
        wait = 0.0
        for when, used in self.sent:
            if total + tokens <= self.budget:
                break
            total -= used
            wait = when + WINDOW - now
        return wait

    async def before(self, tokens: int) -> None:
        if not self.budget:
            return
        wait = self.delay(tokens)
        if wait > 0:
            waits = current_waits.get()
            if waits:
                waits.pacing += wait
                waits.on_wait(wait)
            await self.sleep(wait)

    def record(self, tokens: int) -> None:
        if self.budget:
            self.sent.append((self.clock(), tokens))


def estimate_tokens(messages: list, tools: list | None) -> int:
    """Rough: four characters to a token."""
    return len(json.dumps([messages, tools], default=str)) // 4 + REPLY_ALLOWANCE


def status_of(error: Exception) -> int | None:
    """The HTTP status of a provider error: LiteLLM calls it status_code, Google's library code."""
    for name in ("status_code", "code"):
        value = getattr(error, name, None)
        if isinstance(value, int):
            return value
    return None


def is_dropped_connection(error: Exception) -> bool:
    """The network failed before any answer came: worth another try."""
    if isinstance(error, ConnectionError):
        return True
    try:
        import httpx
    except ImportError:
        return False
    return isinstance(error, httpx.TransportError)


def describe(error: Exception) -> str:
    """What the provider said, for the log: status and message, secrets hidden."""
    status = status_of(error)
    where = f"HTTP {status}" if status else "no HTTP status"
    text = mask_text(f"{type(error).__name__}: {error}")
    return f"{where}: {text[:LOGGED_ERROR_CHARS]}"


async def send(request, tokens: int, pacer: Pacer, sleep=asyncio.sleep, name: str = "model"):
    """Run request() inside the budget. On a 429, or on a 5xx or dropped connection, wait and
    try again; the waiting is counted as waiting. Any other error goes up as it is."""
    attempt = 0
    failures = 0  # errors that were not a 429
    while True:
        await pacer.before(tokens)
        attempt += 1
        try:
            response = await request()
        except Exception as error:
            log.warning("%s call failed (attempt %d): %s", name, attempt, describe(error))
            status = status_of(error)
            waits = current_waits.get()
            if waits is None:  # used outside an investigation: nothing to count against
                raise
            if status == 429:
                wait = wait_asked_for(error) + MARGIN
                if waits.after_refusals + wait > waits.cap:
                    raise RateLimited(
                        f"asked to wait {wait:.0f} s after waiting {waits.after_refusals:.0f} s; "
                        f"the cap is {waits.cap:.0f} s"
                    ) from error
            elif status in TRANSIENT or is_dropped_connection(error):
                failures += 1
                wait = BACKOFF_START * 2 ** (failures - 1)
                if failures > BACKOFF_RETRIES or waits.after_refusals + wait > waits.cap:
                    raise
            else:
                raise
            log.warning("%s: trying again in %.1f s (counted as waiting)", name, wait)
            waits.after_refusals += wait
            waits.on_wait(wait)
            await sleep(wait)
        else:
            usage = getattr(response, "usage", None)
            pacer.record(getattr(usage, "total_tokens", None) or tokens)
            return response
