"""Failure switches that are changed while the service runs (POST /admin/chaos).

They act like failures with no deploy: the model provider has trouble, the search index
gets worse, or conversations grow long. Failures caused BY a deploy are not here: they are
ordinary settings with bad values (see config.py).

IMPORTANT: nothing here may write a log line that mentions chaos.
"""

import random

from pydantic import BaseModel, ConfigDict, Field


class Switches(BaseModel):
    model_config = ConfigDict(extra="forbid")

    llm_slow_ms: int = Field(0, ge=0, le=60_000)  # provider is slow
    llm_error_rate: float = Field(0.0, ge=0.0, le=1.0)  # provider is failing
    retrieval_score_factor: float = Field(1.0, ge=0.0, le=1.0)  # search quality drops
    history_tokens: int = Field(0, ge=0, le=50_000)  # old chat sent along: cost spike


class Chaos:
    def __init__(self) -> None:
        self.current = Switches()  # everything off

    def update(self, changes: dict) -> None:
        """Change only the switches that were sent. Values are checked again."""
        self.current = Switches(**{**self.current.model_dump(), **changes})

    def reset(self) -> None:
        self.current = Switches()

    def llm_should_fail(self) -> bool:
        return random.random() < self.current.llm_error_rate
