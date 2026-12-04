"""The SupportLoop API.

Run locally:  uvicorn services.supportloop.main:app --port 8081 --no-access-log
"""

import asyncio
import logging
import secrets
import time
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .chaos import Chaos
from .cloud_settings import SharedFlags, parameter_client, read_secret
from .config import load_config
from .json_logging import setup_logging
from .wrapper import AnswerFailed, answer

# Paths that do not get a request log line.
UNLOGGED_PATHS = ("/health", "/admin/chaos")

log = logging.getLogger("supportloop")


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    # A real bank would take the customer from their login, not from the request. The strict
    # patterns matter: these values become part of a URL.
    customer_id: str | None = Field(None, pattern=r"^cust-\d{3}$")
    transfer_id: str | None = Field(None, pattern=r"^TRF-\d{4}$")


def create_app(transactions_transport=None, parameter_store=None) -> FastAPI:
    """The arguments let tests do without a network: the transactions app, and AWS."""
    setup_logging()
    config = load_config()
    chaos = Chaos()
    app = FastAPI(title="supportloop")
    # Every log line says which service and revision wrote it.
    who = {"service": config.service, "revision": config.revision}

    # The settings are listed one by one so a secret can never be logged by accident.
    settings = {
        "llm_model": config.llm_model,
        "llm_timeout_ms": config.llm_timeout_ms,
        "prompt_version": config.prompt_version,
        "retrieval_top_k": config.retrieval_top_k,
        "search_index": config.search_index,
        "transactions_url": config.transactions_url,
        "transactions_timeout_ms": config.transactions_timeout_ms,
        "transactions_auth": config.transactions_auth,
    }
    log.info("service started", extra={"fields": {**who, **settings}})

    # Only on AWS: shared switches and the password come from Parameter Store.
    flags = None
    admin_token = config.admin_token
    if config.runtime_flags_parameter or config.admin_token_parameter:
        store = parameter_store or parameter_client(config.aws_region)
        if config.admin_token_parameter:
            admin_token = read_secret(store, config.admin_token_parameter)
        if config.runtime_flags_parameter:
            flags = SharedFlags(chaos, store, config.runtime_flags_parameter)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        if request.url.path in UNLOGGED_PATHS:
            return await call_next(request)
        if flags:
            try:
                await asyncio.to_thread(flags.refresh)
            except Exception as error:  # noqa: BLE001 - keep the last values and keep serving
                log.warning(
                    "settings refresh failed",
                    extra={"fields": {**who, "error_type": type(error).__name__}},
                )

        request.state.request_id = uuid.uuid4().hex[:12]
        fields = {**who, "request_id": request.state.request_id}
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as error:
            log.exception(
                "unhandled exception",
                extra={"fields": {**fields, "error_type": type(error).__name__}},
            )
            response = JSONResponse({"detail": "internal error"}, status_code=500)

        fields |= {
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        level = logging.ERROR if response.status_code >= 500 else logging.INFO
        log.log(level, "request finished", extra={"fields": fields})
        return response

    @app.get("/health")
    def health():
        return {"status": "ok", **who}

    # The question itself is never logged: it is customer text.
    @app.post("/chat")
    async def chat(body: Question, request: Request):
        fields = {**who, "request_id": request.state.request_id}
        try:
            return await answer(
                body.question,
                body.customer_id,
                body.transfer_id,
                config,
                chaos,
                fields,
                transactions_transport,
            )
        except AnswerFailed as failure:
            raise HTTPException(failure.status, failure.detail) from None

    # ---------- chaos endpoint (for the chaos lab only) ----------

    def require_chaos_token(x_chaos_token: str = Header("")) -> None:
        if not admin_token:
            raise HTTPException(404, "Not Found")
        # compare_digest takes the same time for right and wrong guesses.
        if not secrets.compare_digest(x_chaos_token.encode(), admin_token.encode()):
            raise HTTPException(401, "wrong chaos token")

    admin = {"dependencies": [Depends(require_chaos_token)], "include_in_schema": False}

    def shared(action, **options) -> None:
        """Read or write the shared switches. Here a failure must be seen by the caller."""
        if flags:
            try:
                action(flags, **options)
            except Exception as error:
                raise HTTPException(502, "cannot reach the parameter store") from error

    @app.get("/admin/chaos", **admin)
    def read_chaos():
        shared(SharedFlags.refresh, force=True)
        return chaos.current.model_dump()

    @app.post("/admin/chaos", **admin)
    def set_chaos(changes: dict):
        shared(SharedFlags.refresh, force=True)  # build on what the other copies have
        try:
            chaos.update(changes)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        shared(SharedFlags.save)
        return chaos.current.model_dump()

    @app.delete("/admin/chaos", **admin)
    def reset_chaos():
        shared(SharedFlags.refresh, force=True)
        chaos.reset()
        shared(SharedFlags.save, reset=True)
        return chaos.current.model_dump()

    return app


app = create_app()
