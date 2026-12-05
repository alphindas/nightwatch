import asyncio
import json
import logging
import time
import tomllib
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from services.transactions.cache import QueryCache
from services.transactions.main import create_app, memory_mb
from tests.log_collector import Collector

ROOT = Path(__file__).resolve().parent.parent
LIST = "/customers/cust-001/transactions"
TRANSFER = "/transfers/TRF-1001"
TOKEN = {"X-Chaos-Token": "test-token"}
SETTINGS = [
    "K_SERVICE",
    "K_REVISION",
    "AWS_LAMBDA_FUNCTION_NAME",
    "AWS_LAMBDA_FUNCTION_VERSION",
    "DEFAULT_CURRENCY",
    "DB_POOL_SIZE",
    "DB_TIMEOUT_MS",
    "QUERY_CACHE_MAX_ENTRIES",
    "MEMORY_WARN_MB",
    "ADMIN_TOKEN",
    "ADMIN_TOKEN_PARAMETER",
    "RUNTIME_FLAGS_PARAMETER",
    "QUERIES_PER_REQUEST",
    "AWS_REGION",
]


def send_at_once(client, count):
    """Send many requests at the same time, like real traffic."""

    async def run():
        transport = httpx2.ASGITransport(app=client.app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as session:
            return await asyncio.gather(*(session.get(LIST) for _ in range(count)))

    return asyncio.run(run())


@pytest.fixture
def make_app(monkeypatch):
    """Build a fresh app with the given environment variables and capture its logs."""
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    collector = Collector()

    def build(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        client = TestClient(create_app())
        logging.getLogger("transactions").addHandler(collector)
        return client, collector

    yield build
    logging.getLogger("transactions").removeHandler(collector)


def test_recent_transactions_and_transfer_status(make_app):
    client, _ = make_app()
    listed = client.get(LIST).json()
    assert listed["currency"] == "INR"
    assert listed["transactions"][0]["transfer_id"] == "TRF-1001"
    assert client.get(TRANSFER).json()["status"] == "pending"


def test_unknown_customer_and_transfer(make_app):
    client, _ = make_app()
    assert client.get("/customers/cust-999/transactions").status_code == 404
    assert client.get("/transfers/TRF-9999").status_code == 404


def test_request_log_has_the_fields_nightwatch_needs(make_app):
    client, logs = make_app(K_REVISION="transactions-00002")
    client.get(LIST)
    entry = logs.entries("request finished")[0]
    assert entry["severity"] == "INFO"
    assert entry["revision"] == "transactions-00002"
    assert entry["status"] == 200
    assert entry["path"] == "/customers/{customer_id}/transactions"
    assert entry["latency_ms"] >= 0
    assert entry["memory_mb"] > 0
    assert entry["request_id"]


def test_logs_never_contain_customer_or_transfer_ids(make_app):
    client, logs = make_app()
    client.get(LIST)
    client.get(TRANSFER)
    client.get("/no/such/cust-001")
    assert not [line for line in logs.lines if "cust-" in line or "TRF-" in line]


def test_healthy_service_logs_no_warnings_under_load(make_app):
    # Memory is measured for the whole test process, which can be over the 400 MB default.
    client, logs = make_app(MEMORY_WARN_MB="100000")
    assert all(r.status_code == 200 for r in send_at_once(client, 20))
    assert {e["severity"] for e in logs.entries()} == {"INFO"}


def test_small_pool_makes_requests_slow_under_load(make_app):
    client, logs = make_app(DB_POOL_SIZE="1")
    started = time.perf_counter()
    assert all(r.status_code == 200 for r in send_at_once(client, 20))
    assert time.perf_counter() - started > 0.4  # 20 queries, one after another
    waits = logs.entries("waited for a database connection")
    assert waits[0]["pool_size"] == 1
    assert waits[0]["wait_ms"] > 200


def test_short_timeout_causes_errors(make_app):
    client, logs = make_app(DB_TIMEOUT_MS="1")
    assert client.get(LIST).status_code == 503
    entry = logs.entries("database query timed out")[0]
    assert entry["error_type"] == "QueryTimeout"
    assert entry["timeout_ms"] == 1


def test_unlimited_cache_keeps_growing(make_app):
    unlimited, limited = QueryCache(0), QueryCache(5)
    for number in range(20):
        unlimited.add(str(number))
        limited.add(str(number))
    assert len(unlimited.entries) == 20
    assert list(limited.entries) == ["15", "16", "17", "18", "19"]


def test_cache_limit_setting_is_used(make_app):
    client, logs = make_app(QUERY_CACHE_MAX_ENTRIES="0", MEMORY_WARN_MB="1")
    send_at_once(client, 20)
    assert logs.entries("high memory usage")


def test_startup_log_shows_settings_but_not_the_token(make_app, capsys):
    make_app(QUERY_CACHE_MAX_ENTRIES="0", DB_POOL_SIZE="1", ADMIN_TOKEN="test-token")
    printed = capsys.readouterr().out
    entry = json.loads(printed.splitlines()[0])
    assert entry["message"] == "service started"
    assert entry["query_cache_max_entries"] == 0
    assert entry["db_pool_size"] == 1
    assert "test-token" not in printed
    assert "chaos" not in printed.lower()


@pytest.mark.parametrize(
    "name, value",
    [("DB_POOL_SIZE", "0"), ("DB_TIMEOUT_MS", "0"), ("QUERY_CACHE_MAX_ENTRIES", "-1")],
)
def test_impossible_settings_stop_the_service_starting(make_app, name, value):
    with pytest.raises(ValueError, match=name):
        make_app(**{name: value})


def test_runtime_slow_switch(make_app):
    client, logs = make_app(ADMIN_TOKEN="test-token")
    client.post("/admin/chaos", json={"slow_ms": 600}, headers=TOKEN)
    client.get(LIST)
    assert logs.entries("request finished")[0]["latency_ms"] >= 600
    assert logs.entries("slow database query")[0]["dependency"] == "transactions-db"


def test_runtime_error_switch(make_app):
    client, logs = make_app(ADMIN_TOKEN="test-token")
    client.post("/admin/chaos", json={"error_rate": 1}, headers=TOKEN)
    assert client.get(LIST).status_code == 503
    assert logs.entries("database connection failed")[0]["error_type"] == "ConnectionError"
    assert logs.entries("request finished")[0]["severity"] == "ERROR"
    assert client.get("/health").status_code == 200


def test_bad_currency_breaks_only_transaction_lists(make_app):
    client, logs = make_app(DEFAULT_CURRENCY="INRR")
    assert client.get(LIST).status_code == 500
    assert client.get(TRANSFER).status_code == 200
    errors = [e for e in logs.entries() if e.get("error_type") == "ConfigError"]
    assert errors[0]["setting"] == "DEFAULT_CURRENCY"
    assert "INRR" in errors[0]["message"]


def test_runtime_leak_grows_memory_and_warns(make_app):
    client, logs = make_app(MEMORY_WARN_MB="1", ADMIN_TOKEN="test-token")
    client.post("/admin/chaos", json={"leak_kb": 10240}, headers=TOKEN)
    before = memory_mb()
    for _ in range(5):
        client.get(LIST)
    assert memory_mb() - before > 40  # 5 requests x 10 MB
    assert logs.entries("high memory usage")
    assert client.delete("/admin/chaos", headers=TOKEN).json()["leaked_kb"] == 0


def test_chaos_endpoint_is_off_without_a_token(make_app):
    client, _ = make_app()
    assert client.get("/admin/chaos", headers=TOKEN).status_code == 404
    assert client.post("/admin/chaos", json={"error_rate": 1}, headers=TOKEN).status_code == 404


def test_chaos_endpoint_rejects_wrong_token_and_bad_values(make_app):
    client, _ = make_app(ADMIN_TOKEN="test-token")
    wrong = {"X-Chaos-Token": "guess"}
    assert client.post("/admin/chaos", json={"error_rate": 1}, headers=wrong).status_code == 401
    assert client.post("/admin/chaos", json={"error_rate": 1}).status_code == 401
    for bad in ({"error_rate": 2}, {"slow_ms": -1}, {"unknown": 1}):
        assert client.post("/admin/chaos", json=bad, headers=TOKEN).status_code == 422


def test_chaos_switches_change_and_reset_at_runtime(make_app):
    client, _ = make_app(ADMIN_TOKEN="test-token")
    client.post("/admin/chaos", json={"error_rate": 1}, headers=TOKEN)
    assert client.get(LIST).status_code == 503
    client.delete("/admin/chaos", headers=TOKEN)
    assert client.get(LIST).status_code == 200


def test_startup_settings_cannot_switch_on_failures(make_app, monkeypatch):
    """Only the admin endpoint can. Settings are visible to the "what changed?" agent."""
    monkeypatch.setenv("CHAOS_ERROR_RATE", "1")
    client, _ = make_app()
    assert client.get(LIST).status_code == 200


def test_logs_never_give_away_the_chaos_lab(make_app):
    """If the logs said "chaos", NightWatch would be reading the answer."""
    client, logs = make_app(ADMIN_TOKEN="test-token", MEMORY_WARN_MB="1")
    client.post(
        "/admin/chaos",
        json={"slow_ms": 1, "error_rate": 1, "leak_kb": 1},
        headers=TOKEN,
    )
    client.get(LIST)
    client.delete("/admin/chaos", headers=TOKEN)
    assert logs.lines
    assert not [line for line in logs.lines if "chaos" in line.lower()]
    assert not [line for line in logs.lines if "test-token" in line]


def test_unexpected_crash_is_logged_with_stack_trace(make_app, monkeypatch):
    client, logs = make_app()

    def crash(_):
        raise RuntimeError("boom")

    monkeypatch.setattr("services.transactions.chaos.Chaos.leak_memory", crash)
    assert client.get(LIST).status_code == 500
    entry = logs.entries("unhandled exception")[0]
    assert entry["error_type"] == "RuntimeError"
    assert "boom" in entry["stack_trace"]


def test_docker_requirements_match_pyproject():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    lines = (ROOT / "services/transactions/requirements.txt").read_text().splitlines()
    pinned = [line for line in lines if line and not line.startswith("#")]
    assert pinned == pyproject["project"]["optional-dependencies"]["transactions"]


# ---------- several queries per request (used on AWS) ----------


def test_with_one_connection_a_single_request_queues_behind_itself(make_app):
    """On Lambda a copy serves one request at a time, so only this makes the pool matter."""
    client, logs = make_app(DB_POOL_SIZE="1", QUERIES_PER_REQUEST="8")
    assert client.get(TRANSFER).status_code == 200
    waited = logs.entries("waited for a database connection")
    assert [entry["pool_size"] for entry in waited] == [1]


def test_a_healthy_pool_runs_the_eight_queries_side_by_side(make_app):
    client, logs = make_app(QUERIES_PER_REQUEST="8")
    assert client.get(TRANSFER).status_code == 200
    assert not logs.entries("waited for a database connection")


def test_one_timed_out_query_fails_the_request_once(make_app):
    client, logs = make_app(DB_TIMEOUT_MS="1", QUERIES_PER_REQUEST="8")
    assert client.get(TRANSFER).status_code == 503
    assert len(logs.entries("database query timed out")) == 1
