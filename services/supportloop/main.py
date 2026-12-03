"""The SupportLoop API.

Run locally:  uvicorn services.supportloop.main:app --port 8081 --no-access-log
"""

import logging
import secrets
import time
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .chaos import Chaos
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


def create_app(transactions_transport=None) -> FastAPI:
    """transactions_transport lets tests call the transactions app without a network."""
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

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        if request.url.path in UNLOGGED_PATHS:
            return await call_next(request)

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
        if not config.admin_token:
            raise HTTPException(404, "Not Found")
        # compare_digest takes the same time for right and wrong guesses.
        if not secrets.compare_digest(x_chaos_token.encode(), config.admin_token.encode()):
            raise HTTPException(401, "wrong chaos token")

    admin = {"dependencies": [Depends(require_chaos_token)], "include_in_schema": False}

    @app.get("/admin/chaos", **admin)
    def read_chaos():
        return chaos.current.model_dump()

    @app.post("/admin/chaos", **admin)
    def set_chaos(changes: dict):
        try:
            chaos.update(changes)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return read_chaos()

    @app.delete("/admin/chaos", **admin)
    def reset_chaos():
        chaos.reset()
        return read_chaos()

    return app


app = create_app()
