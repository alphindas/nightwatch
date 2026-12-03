import asyncio
import json
import logging
import time
import tomllib
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from services.orders.cache import QueryCache
from services.orders.main import create_app, memory_mb
from tests.log_collector import Collector

ROOT = Path(__file__).resolve().parent.parent
ORDER = {"item": "keyboard", "quantity": 2, "unit_price": 25.5}
TOKEN = {"X-Chaos-Token": "test-token"}
SETTINGS = [
    "K_SERVICE",
    "K_REVISION",
    "ORDER_CURRENCY",
    "DB_POOL_SIZE",
    "DB_TIMEOUT_MS",
    "QUERY_CACHE_MAX_ENTRIES",
    "MEMORY_WARN_MB",
    "ADMIN_TOKEN",
]


def send_at_once(client, count):
    """Send many requests at the same time, like real traffic."""

    async def run():
        transport = httpx2.ASGITransport(app=client.app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as session:
            return await asyncio.gather(*(session.get("/orders") for _ in range(count)))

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
        logging.getLogger("orders").addHandler(collector)
        return client, collector

    yield build
    logging.getLogger("orders").removeHandler(collector)


def test_create_and_read_order(make_app):
    client, _ = make_app()
    created = client.post("/orders", json=ORDER)
    assert created.status_code == 201
    assert created.json()["total"] == 51.0
    assert client.get(f"/orders/{created.json()['id']}").json() == created.json()
    assert client.get("/orders").json() == [created.json()]


def test_missing_order_and_invalid_input(make_app):
    client, _ = make_app()
    assert client.get("/orders/nope").status_code == 404
    assert client.post("/orders", json={**ORDER, "quantity": 0}).status_code == 422


def test_request_log_has_the_fields_nightwatch_needs(make_app):
    client, logs = make_app(K_REVISION="orders-00002")
    client.post("/orders", json=ORDER)
    entry = logs.entries("request finished")[0]
    assert entry["severity"] == "INFO"
    assert entry["revision"] == "orders-00002"
    assert entry["status"] == 201
    assert entry["path"] == "/orders"
    assert entry["latency_ms"] >= 0
    assert entry["memory_mb"] > 0
    assert entry["request_id"]


def test_healthy_service_logs_no_warnings_under_load(make_app):
    client, logs = make_app()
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
    assert client.get("/orders").status_code == 503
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
    client.get("/orders")
    assert logs.entries("request finished")[0]["latency_ms"] >= 600
    assert logs.entries("slow database query")[0]["dependency"] == "orders-db"


def test_runtime_error_switch(make_app):
    client, logs = make_app(ADMIN_TOKEN="test-token")
    client.post("/admin/chaos", json={"error_rate": 1}, headers=TOKEN)
    assert client.get("/orders").status_code == 503
    assert logs.entries("database connection failed")[0]["error_type"] == "ConnectionError"
    assert logs.entries("request finished")[0]["severity"] == "ERROR"
    assert client.get("/health").status_code == 200


def test_bad_config_breaks_only_order_creation(make_app):
    client, logs = make_app(ORDER_CURRENCY="USDD")
    assert client.post("/orders", json=ORDER).status_code == 500
    assert client.get("/orders").status_code == 200
    errors = [e for e in logs.entries() if e.get("error_type") == "ConfigError"]
    assert errors[0]["setting"] == "ORDER_CURRENCY"
    assert "USDD" in errors[0]["message"]


def test_runtime_leak_grows_memory_and_warns(make_app):
    client, logs = make_app(MEMORY_WARN_MB="1", ADMIN_TOKEN="test-token")
    client.post("/admin/chaos", json={"leak_kb": 10240}, headers=TOKEN)
    before = memory_mb()
    for _ in range(5):
        client.get("/orders")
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
    assert client.get("/orders").status_code == 503
    client.delete("/admin/chaos", headers=TOKEN)
    assert client.get("/orders").status_code == 200


def test_startup_settings_cannot_switch_on_failures(make_app, monkeypatch):
    """Only the admin endpoint can. Settings are visible to the "what changed?" agent."""
    monkeypatch.setenv("CHAOS_ERROR_RATE", "1")
    client, _ = make_app()
    assert client.get("/orders").status_code == 200


def test_logs_never_give_away_the_chaos_lab(make_app):
    """If the logs said "chaos", NightWatch would be reading the answer."""
    client, logs = make_app(ADMIN_TOKEN="test-token", MEMORY_WARN_MB="1")
    client.post(
        "/admin/chaos",
        json={"slow_ms": 1, "error_rate": 1, "leak_kb": 1},
        headers=TOKEN,
    )
    client.get("/orders")
    client.delete("/admin/chaos", headers=TOKEN)
    assert logs.lines
    assert not [line for line in logs.lines if "chaos" in line.lower()]
    assert not [line for line in logs.lines if "test-token" in line]


def test_unexpected_crash_is_logged_with_stack_trace(make_app, monkeypatch):
    client, logs = make_app()

    def crash(_):
        raise RuntimeError("boom")

    monkeypatch.setattr("services.orders.chaos.Chaos.leak_memory", crash)
    assert client.get("/orders").status_code == 500
    entry = logs.entries("unhandled exception")[0]
    assert entry["error_type"] == "RuntimeError"
    assert "boom" in entry["stack_trace"]


def test_docker_requirements_match_pyproject():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    lines = (ROOT / "services/orders/requirements.txt").read_text().splitlines()
    pinned = [line for line in lines if line and not line.startswith("#")]
    assert pinned == pyproject["project"]["optional-dependencies"]["orders"]
