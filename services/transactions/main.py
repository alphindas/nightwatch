"""The transactions API: a customer's recent transactions and the status of a transfer.

All data is made up (data.py). There is no login: this is a demo service for NightWatch.

Run locally:  uvicorn services.transactions.main:app --port 8080 --no-access-log
"""

import logging
import secrets
import time
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from .cache import QueryCache
from .chaos import Chaos
from .config import SUPPORTED_CURRENCIES, load_config
from .data import TRANSACTIONS, TRANSFERS
from .database import Database, QueryTimeout
from .json_logging import setup_logging

# Above these, a healthy service has something worth a warning.
SLOW_QUERY_MS = 500
LONG_POOL_WAIT_MS = 200

# Paths that do not get a request log line.
UNLOGGED_PATHS = ("/health", "/admin/chaos")

log = logging.getLogger("transactions")


def memory_mb() -> float:
    """Memory this process is using now (Linux only, which covers WSL and Cloud Run)."""
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    return 0.0


def create_app() -> FastAPI:
    setup_logging()
    config = load_config()
    chaos = Chaos()
    database = Database(config.db_pool_size, config.db_timeout_ms)
    cache = QueryCache(config.query_cache_max_entries)
    app = FastAPI(title="transactions")
    # Every log line says which service and revision wrote it.
    who = {"service": config.service, "revision": config.revision}

    # The settings are listed one by one so a secret can never be logged by accident.
    settings = {
        "default_currency": config.default_currency,
        "db_pool_size": config.db_pool_size,
        "db_timeout_ms": config.db_timeout_ms,
        "query_cache_max_entries": config.query_cache_max_entries,
    }
    log.info("service started", extra={"fields": {**who, **settings}})

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        if request.url.path in UNLOGGED_PATHS:
            return await call_next(request)

        request.state.request_id = uuid.uuid4().hex[:12]
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as error:
            log.exception(
                "unhandled exception",
                extra={
                    "fields": {
                        **who,
                        "request_id": request.state.request_id,
                        "error_type": type(error).__name__,
                    }
                },
            )
            response = JSONResponse({"detail": "internal error"}, status_code=500)

        used_mb = memory_mb()
        # The route pattern, not the real path, which would put customer ids in the logs.
        route = request.scope.get("route")
        fields = {
            **who,
            "request_id": request.state.request_id,
            "method": request.method,
            "path": route.path if route else "unknown",
            "status": response.status_code,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "memory_mb": used_mb,
        }
        level = logging.ERROR if response.status_code >= 500 else logging.INFO
        log.log(level, "request finished", extra={"fields": fields})
        if used_mb > config.memory_warn_mb:
            log.warning(
                "high memory usage",
                extra={"fields": {**who, "memory_mb": used_mb}},
            )
        return response

    async def use_database(request: Request) -> None:
        """Every lookup goes through the database. Failures show up here."""
        chaos.leak_memory()
        fields = {**who, "request_id": request.state.request_id, "dependency": "transactions-db"}

        if chaos.should_fail():
            log.error(
                "database connection failed",
                extra={"fields": {**fields, "error_type": "ConnectionError"}},
            )
            raise HTTPException(503, "database unavailable")

        try:
            wait_ms, query_ms = await database.query(extra_ms=chaos.current.slow_ms)
        except QueryTimeout:
            log.error(
                "database query timed out",
                extra={
                    "fields": {
                        **fields,
                        "error_type": "QueryTimeout",
                        "timeout_ms": config.db_timeout_ms,
                    }
                },
            )
            raise HTTPException(503, "database unavailable") from None

        if wait_ms > LONG_POOL_WAIT_MS:
            log.warning(
                "waited for a database connection",
                extra={"fields": {**fields, "wait_ms": wait_ms, "pool_size": config.db_pool_size}},
            )
        if query_ms > SLOW_QUERY_MS:
            log.warning(
                "slow database query",
                extra={"fields": {**fields, "duration_ms": query_ms}},
            )
        cache.add(request.state.request_id)

    @app.get("/health")
    def health():
        return {"status": "ok", **who}

    @app.get("/customers/{customer_id}/transactions", dependencies=[Depends(use_database)])
    def recent_transactions(customer_id: str, request: Request):
        # The service still starts with a bad value, so the failure appears in live
        # traffic, the way many real config mistakes do.
        if config.default_currency not in SUPPORTED_CURRENCIES:
            log.error(
                f"unsupported currency {config.default_currency!r} in setting DEFAULT_CURRENCY",
                extra={
                    "fields": {
                        **who,
                        "request_id": request.state.request_id,
                        "error_type": "ConfigError",
                        "setting": "DEFAULT_CURRENCY",
                    }
                },
            )
            raise HTTPException(500, "service is misconfigured")

        if customer_id not in TRANSACTIONS:
            raise HTTPException(404, "customer not found")
        return {
            "currency": config.default_currency,
            "transactions": TRANSACTIONS[customer_id],
        }

    @app.get("/transfers/{transfer_id}", dependencies=[Depends(use_database)])
    def transfer_status(transfer_id: str):
        if transfer_id not in TRANSFERS:
            raise HTTPException(404, "transfer not found")
        return TRANSFERS[transfer_id]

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
        return {**chaos.current.model_dump(), "leaked_kb": chaos.leaked_kb}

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
