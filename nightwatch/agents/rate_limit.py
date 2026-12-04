"""Living inside a provider's rate limit (Groq's free plan: 8,000 tokens a minute).

Two things, both done below the agent, so a wait is never counted as a model call:
  waiting    on HTTP 429, wait as long as the provider says, then send the same request again.
             The total per investigation is capped; past the cap it ends as "rate_limited".
  pacing     with NIGHTWATCH_TPM_BUDGET set, wait before a request that would take the last
             60 seconds over that many tokens.
Time spent in either is recorded apart from the time the investigation took.
"""

import asyncio
import json
import re
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass

MARGIN = 1.0  # seconds added to the provider's own figure
DEFAULT_WAIT = 10.0  # if a 429 names no time
WINDOW = 60.0
REPLY_ALLOWANCE = 500  # tokens guessed for the answer when estimating a request

TRY_AGAIN = re.compile(r"try again in ((?:[\d.]+(?:ms|h|m|s))+)")
SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}


class RateLimited(Exception):
    """Still refused, and waiting any longer would pass the cap."""


@dataclass
class Waits:
    """The waiting done for one investigation."""

    cap: float  # most seconds to spend waiting after 429s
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


async def send(request, tokens: int, pacer: Pacer, sleep=asyncio.sleep):
    """Run request() inside the budget, waiting and trying again on a 429."""
    from litellm import RateLimitError

    while True:
        await pacer.before(tokens)
        try:
            response = await request()
        except RateLimitError as error:
            wait = wait_asked_for(error) + MARGIN
            waits = current_waits.get()
            if waits is None:  # used outside an investigation: nothing to count against
                raise
            if waits.after_refusals + wait > waits.cap:
                raise RateLimited(
                    f"asked to wait {wait:.0f} s after waiting {waits.after_refusals:.0f} s; "
                    f"the cap is {waits.cap:.0f} s"
                ) from error
            waits.after_refusals += wait
            waits.on_wait(wait)
            await sleep(wait)
        else:
            usage = getattr(response, "usage", None)
            pacer.record(getattr(usage, "total_tokens", None) or tokens)
            return response
