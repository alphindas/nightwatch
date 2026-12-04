"""The thin wrapper around SupportLoop: failure switches and AI metrics.

It calls the app's search and model, measures them, and logs tokens, cost, latency and
retrieval score. The app itself (standin.py) knows nothing about any of this.
"""

import asyncio
import logging
import time

from . import standin, transactions_client
from .chaos import Chaos
from .config import Config

# US dollars per million (input, output) tokens. INVENTED prices for the stand-in models.
PRICES = {"standin-small": (0.10, 0.40), "standin-large": (2.00, 8.00)}

SLOW_LLM_MS = 1000
LOW_RETRIEVAL_SCORE = 0.2

log = logging.getLogger("supportloop")


class AnswerFailed(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    input_price, output_price = PRICES[model]
    return round((input_tokens * input_price + output_tokens * output_price) / 1_000_000, 8)


def milliseconds_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


async def answer(
    question: str,
    customer_id: str | None,
    transfer_id: str | None,
    config: Config,
    chaos: Chaos,
    fields: dict,
    transport=None,
) -> dict:
    """Answer one question. `fields` (service, revision, request id) go on every log line."""
    try:
        documents = find_documents(question, config, chaos, fields)
        account = ""
        if (customer_id or transfer_id) and standin.account_lookup_needed(question):
            account = await look_up_account(customer_id, transfer_id, config, fields, transport)
        reply = await call_model(question, documents, account, config, chaos, fields)
    except standin.NotFound as error:
        log.error(str(error), extra={"fields": {**fields, "error_type": "ConfigError"}})
        raise AnswerFailed(500, "service is misconfigured") from None
    return {"answer": reply.text, "sources": [doc.id for doc in documents]}


def find_documents(question: str, config: Config, chaos: Chaos, fields: dict) -> list:
    started = time.perf_counter()
    documents = standin.search(question, config.search_index, config.retrieval_top_k)
    for doc in documents:
        doc.score = round(doc.score * chaos.current.retrieval_score_factor, 2)

    best = max((doc.score for doc in documents), default=0.0)
    metrics = {
        **fields,
        "search_index": config.search_index,
        "documents_used": len(documents),
        "retrieval_score": best,
        "retrieval_latency_ms": milliseconds_since(started),
    }
    log.info("documents retrieved", extra={"fields": metrics})
    if best < LOW_RETRIEVAL_SCORE:
        log.warning("low retrieval score", extra={"fields": metrics})
    return documents


async def look_up_account(customer_id, transfer_id, config: Config, fields: dict, transport) -> str:
    """Ask the transactions service. The account facts themselves are never logged."""
    fields = {**fields, "dependency": "transactions-api"}
    started = time.perf_counter()
    try:
        facts = await asyncio.wait_for(
            transactions_client.account_facts(
                config.transactions_url,
                customer_id,
                transfer_id,
                config.transactions_auth,
                transport,
                config.aws_region,
            ),
            timeout=config.transactions_timeout_ms / 1000,
        )
    except TimeoutError:
        log.error(
            "transactions request timed out",
            extra={
                "fields": {
                    **fields,
                    "error_type": "Timeout",
                    "timeout_ms": config.transactions_timeout_ms,
                }
            },
        )
        raise AnswerFailed(504, "account service timed out") from None
    except transactions_client.LookupFailed as error:
        log.error(
            "transactions request failed",
            extra={"fields": {**fields, "error_type": error.kind, "upstream_status": error.status}},
        )
        raise AnswerFailed(502, "account service unavailable") from None

    log.info(
        "transactions call finished",
        extra={"fields": {**fields, "transactions_latency_ms": milliseconds_since(started)}},
    )
    return facts


async def call_model(
    question: str, documents: list, account: str, config: Config, chaos: Chaos, fields: dict
):
    system_prompt = standin.get_prompt(config.prompt_version)
    fields = {**fields, "model": config.llm_model, "prompt_version": config.prompt_version}
    failed = {**fields, "dependency": "llm-provider"}

    if chaos.llm_should_fail():
        log.error(
            "llm request failed: 503 service unavailable",
            extra={"fields": {**failed, "error_type": "ProviderError"}},
        )
        raise AnswerFailed(502, "language model unavailable")

    async def call():
        await asyncio.sleep(chaos.current.llm_slow_ms / 1000)
        history = "word" * chaos.current.history_tokens  # 4 characters = 1 token
        return await standin.generate(
            question, documents, system_prompt, config.llm_model, history, account
        )

    started = time.perf_counter()
    try:
        reply = await asyncio.wait_for(call(), timeout=config.llm_timeout_ms / 1000)
    except TimeoutError:
        log.error(
            "llm request timed out",
            extra={
                "fields": {**failed, "error_type": "Timeout", "timeout_ms": config.llm_timeout_ms}
            },
        )
        raise AnswerFailed(504, "language model timed out") from None

    metrics = {
        **fields,
        "input_tokens": reply.input_tokens,
        "output_tokens": reply.output_tokens,
        "cost_usd": cost_usd(config.llm_model, reply.input_tokens, reply.output_tokens),
        "llm_latency_ms": milliseconds_since(started),
    }
    log.info("llm call finished", extra={"fields": metrics})
    if metrics["llm_latency_ms"] > SLOW_LLM_MS:
        log.warning("slow llm response", extra={"fields": metrics})
    return reply
