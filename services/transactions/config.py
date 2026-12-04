"""All settings, read once from environment variables when the service starts."""

import os
from dataclasses import dataclass

SUPPORTED_CURRENCIES = ("INR", "USD", "EUR", "GBP")


@dataclass
class Config:
    # Set automatically by Cloud Run or Lambda. "local" when run on a laptop.
    service: str
    revision: str
    # Real app settings. A wrong value in one of these is a "bad deploy" failure.
    default_currency: str  # account summaries are shown in this currency
    db_pool_size: int  # database connections shared by all requests
    db_timeout_ms: int  # a query taking longer than this is given up
    query_cache_max_entries: int  # 0 means no limit
    # Memory above this is logged as a warning (Cloud Run's default limit is 512 MiB).
    memory_warn_mb: int
    # Password for the admin switch endpoint. Empty means the endpoint is switched off.
    admin_token: str


def read_number(name: str, default: int, lowest: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < lowest:
        raise ValueError(f"{name} must be at least {lowest}")
    return value


def load_config() -> Config:
    return Config(
        service=os.getenv("K_SERVICE") or os.getenv("AWS_LAMBDA_FUNCTION_NAME", "transactions"),
        revision=os.getenv("K_REVISION") or os.getenv("AWS_LAMBDA_FUNCTION_VERSION", "local"),
        default_currency=os.getenv("DEFAULT_CURRENCY", "INR"),
        db_pool_size=read_number("DB_POOL_SIZE", 10, lowest=1),
        db_timeout_ms=read_number("DB_TIMEOUT_MS", 5000, lowest=1),
        query_cache_max_entries=read_number("QUERY_CACHE_MAX_ENTRIES", 50, lowest=0),
        memory_warn_mb=read_number("MEMORY_WARN_MB", 400, lowest=1),
        admin_token=os.getenv("ADMIN_TOKEN", ""),
    )
