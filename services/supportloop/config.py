"""All settings, read once from environment variables when the service starts."""

import os
from dataclasses import dataclass


@dataclass
class Config:
    # Set automatically by Cloud Run. "local" when run on a laptop.
    service: str
    revision: str
    # Real app settings. A wrong value in one of these is a "bad deploy" failure.
    llm_model: str
    llm_timeout_ms: int  # a model call taking longer than this is given up
    prompt_version: str
    retrieval_top_k: int  # how many articles are sent to the model
    search_index: str
    transactions_url: str  # where the transactions service is
    transactions_timeout_ms: int  # a call to it taking longer than this is given up
    # "none" (local) or "id_token": on Cloud Run transactions is private, so each call
    # carries a Google ID token for supportloop's own service account.
    transactions_auth: str
    # Password for the admin switch endpoint. Empty means the endpoint is switched off.
    admin_token: str


def read_number(name: str, default: int, lowest: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < lowest:
        raise ValueError(f"{name} must be at least {lowest}")
    return value


def load_config() -> Config:
    config = Config(
        service=os.getenv("K_SERVICE", "supportloop"),
        revision=os.getenv("K_REVISION", "local"),
        llm_model=os.getenv("LLM_MODEL", "standin-small"),
        llm_timeout_ms=read_number("LLM_TIMEOUT_MS", 10_000, lowest=1),
        prompt_version=os.getenv("PROMPT_VERSION", "v1"),
        retrieval_top_k=read_number("RETRIEVAL_TOP_K", 3, lowest=1),
        search_index=os.getenv("SEARCH_INDEX", "support-v3"),
        transactions_url=os.getenv("TRANSACTIONS_URL", "http://localhost:8080"),
        transactions_timeout_ms=read_number("TRANSACTIONS_TIMEOUT_MS", 3000, lowest=1),
        transactions_auth=os.getenv("TRANSACTIONS_AUTH", "none"),
        admin_token=os.getenv("ADMIN_TOKEN", ""),
    )
    if config.transactions_auth not in ("none", "id_token"):
        raise ValueError("TRANSACTIONS_AUTH must be none or id_token")
    # A token sent over plain http could be read by anyone on the way.
    if config.transactions_auth == "id_token" and not config.transactions_url.startswith(
        "https://"
    ):
        raise ValueError("TRANSACTIONS_AUTH=id_token needs an https TRANSACTIONS_URL")
    return config
