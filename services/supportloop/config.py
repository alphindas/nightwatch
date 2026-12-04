"""All settings, read once from environment variables when the service starts."""

import os
from dataclasses import dataclass


@dataclass
class Config:
    # Set automatically by Cloud Run or Lambda. "local" when run on a laptop.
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
    # In the cloud transactions is private. "none" (local), "id_token" (Cloud Run: a Google
    # ID token) or "sigv4" (Lambda: the request is signed with supportloop's AWS role).
    transactions_auth: str
    aws_region: str  # set automatically by Lambda; used to sign calls and read parameters
    # Password for the admin switch endpoint. Empty means the endpoint is switched off.
    admin_token: str
    # AWS only, both empty elsewhere. Names of Parameter Store entries: the first holds the
    # password (so it never sits in the function's settings), the second the switches that
    # every copy of the service shares.
    admin_token_parameter: str
    runtime_flags_parameter: str


def read_number(name: str, default: int, lowest: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < lowest:
        raise ValueError(f"{name} must be at least {lowest}")
    return value


def load_config() -> Config:
    config = Config(
        service=os.getenv("K_SERVICE") or os.getenv("AWS_LAMBDA_FUNCTION_NAME", "supportloop"),
        revision=os.getenv("K_REVISION") or os.getenv("AWS_LAMBDA_FUNCTION_VERSION", "local"),
        llm_model=os.getenv("LLM_MODEL", "standin-small"),
        llm_timeout_ms=read_number("LLM_TIMEOUT_MS", 10_000, lowest=1),
        prompt_version=os.getenv("PROMPT_VERSION", "v1"),
        retrieval_top_k=read_number("RETRIEVAL_TOP_K", 3, lowest=1),
        search_index=os.getenv("SEARCH_INDEX", "support-v3"),
        transactions_url=os.getenv("TRANSACTIONS_URL", "http://localhost:8080"),
        transactions_timeout_ms=read_number("TRANSACTIONS_TIMEOUT_MS", 3000, lowest=1),
        transactions_auth=os.getenv("TRANSACTIONS_AUTH", "none"),
        aws_region=os.getenv("AWS_REGION", ""),
        admin_token=os.getenv("ADMIN_TOKEN", ""),
        admin_token_parameter=os.getenv("ADMIN_TOKEN_PARAMETER", ""),
        runtime_flags_parameter=os.getenv("RUNTIME_FLAGS_PARAMETER", ""),
    )
    if config.transactions_auth not in ("none", "id_token", "sigv4"):
        raise ValueError("TRANSACTIONS_AUTH must be none, id_token or sigv4")
    # A token or signed request sent over plain http could be read by anyone on the way.
    if config.transactions_auth != "none" and not config.transactions_url.startswith("https://"):
        raise ValueError(
            f"TRANSACTIONS_AUTH={config.transactions_auth} needs an https TRANSACTIONS_URL"
        )
    if config.transactions_auth == "sigv4" and not config.aws_region:
        raise ValueError("TRANSACTIONS_AUTH=sigv4 needs AWS_REGION")
    return config
