"""All settings, read once from environment variables when the service starts."""

import os
from dataclasses import dataclass

SUPPORTED_CURRENCIES = ("USD", "EUR", "GBP", "INR")


@dataclass
class Config:
    # Set automatically by Cloud Run. "local" when run on a laptop.
    service: str
    revision: str
    # Real app setting. A wrong value here is the "bad config" failure.
    order_currency: str
    # Memory above this is logged as a warning (Cloud Run's default limit is 512 MiB).
    memory_warn_mb: int
    # Password for the chaos endpoint. Empty means the endpoint is switched off.
    chaos_token: str


def load_config() -> Config:
    return Config(
        service=os.getenv("K_SERVICE", "orders"),
        revision=os.getenv("K_REVISION", "local"),
        order_currency=os.getenv("ORDER_CURRENCY", "USD"),
        memory_warn_mb=int(os.getenv("MEMORY_WARN_MB", "400")),
        chaos_token=os.getenv("CHAOS_TOKEN", ""),
    )
