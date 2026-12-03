"""Failure switches: break the service on purpose so NightWatch has something to find.

Each switch can be set at startup (environment variable, like a bad deploy) or changed
while running (POST /admin/chaos, like a failure with no deploy).

IMPORTANT: nothing here may write a log line that mentions chaos. The logs must show only
what a real failure would show, otherwise NightWatch is just reading the answer.
"""

import os
import random

from pydantic import BaseModel, ConfigDict, Field

# Safety cap so the memory leak can never eat a whole laptop.
LEAK_CAP_MB = 1024


class Switches(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slow_ms: int = Field(0, ge=0, le=30_000)  # extra database delay per request
    error_rate: float = Field(0.0, ge=0.0, le=1.0)  # share of requests that fail
    leak_kb: int = Field(0, ge=0, le=51_200)  # memory kept forever per request


class Chaos:
    def __init__(self) -> None:
        self.startup = Switches(
            slow_ms=os.getenv("CHAOS_SLOW_MS", "0"),
            error_rate=os.getenv("CHAOS_ERROR_RATE", "0"),
            leak_kb=os.getenv("CHAOS_LEAK_KB", "0"),
        )
        self.current = self.startup.model_copy()
        self.leaked: list[bytes] = []
        self.leaked_kb = 0

    def update(self, changes: dict) -> None:
        """Change only the switches that were sent. Values are checked again."""
        self.current = Switches(**{**self.current.model_dump(), **changes})

    def reset(self) -> None:
        """Go back to the startup values and free the leaked memory."""
        self.current = self.startup.model_copy()
        self.leaked.clear()
        self.leaked_kb = 0

    def should_fail(self) -> bool:
        return random.random() < self.current.error_rate

    def leak_memory(self) -> None:
        size_kb = self.current.leak_kb
        if size_kb and self.leaked_kb + size_kb <= LEAK_CAP_MB * 1024:
            # b"x" * n really writes every byte, so the process memory goes up.
            self.leaked.append(b"x" * (size_kb * 1024))
            self.leaked_kb += size_kb
