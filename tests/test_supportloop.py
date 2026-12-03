import json
import logging
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.supportloop import standin
from services.supportloop.main import create_app
from services.supportloop.wrapper import cost_usd
from tests.log_collector import Collector

ROOT = Path(__file__).resolve().parent.parent
QUESTION = {"question": "How do I reset my password?"}
TOKEN = {"X-Chaos-Token": "test-token"}
SETTINGS = [
    "K_SERVICE",
    "K_REVISION",
    "LLM_MODEL",
    "LLM_TIMEOUT_MS",
    "PROMPT_VERSION",
    "RETRIEVAL_TOP_K",
    "SEARCH_INDEX",
    "ADMIN_TOKEN",
]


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
        logging.getLogger("supportloop").addHandler(collector)
        return client, collector

    yield build
    logging.getLogger("supportloop").removeHandler(collector)


def ask(make_app, **env):
    """Ask the password question once. Returns the response and the two metric logs."""
    client, logs = make_app(**env)
    response = client.post("/chat", json=QUESTION)
    retrieved = logs.entries("documents retrieved")[-1]
    llm = logs.entries("llm call finished")[-1]
    return response, retrieved, llm


def set_switch(client, **switches):
    assert client.post("/admin/chaos", json=switches, headers=TOKEN).status_code == 200


def test_healthy_answer_and_metrics(make_app):
    response, retrieved, llm = ask(make_app)
    assert response.status_code == 200
    assert response.json()["sources"][0] == "reset-password"
    assert "Forgot password" in response.json()["answer"]
    assert standin.INVENTED_CLAIM not in response.json()["answer"]
    assert retrieved["retrieval_score"] >= 0.5
    assert retrieved["documents_used"] == 3
    assert llm["input_tokens"] > 0 and llm["output_tokens"] > 0
    assert llm["cost_usd"] == cost_usd("standin-small", llm["input_tokens"], llm["output_tokens"])
    assert llm["llm_latency_ms"] > 0


def test_cost_formula():
    assert cost_usd("standin-small", 1_000_000, 1_000_000) == 0.5


@pytest.mark.parametrize(
    "question",
    [
        "How can I get a refund?",
        "How do I cancel my plan?",
        "Where is my invoice?",
        "How do I export my data?",
        "How do I create an API key?",
    ],
)
def test_normal_questions_raise_no_warnings(make_app, question):
    client, logs = make_app()
    assert client.post("/chat", json={"question": question}).status_code == 200
    assert {e["severity"] for e in logs.entries()} == {"INFO"}


def test_too_many_documents_raise_tokens(make_app):
    _, _, normal = ask(make_app)
    _, retrieved, spike = ask(make_app, RETRIEVAL_TOP_K="12")
    assert retrieved["documents_used"] == 12
    assert spike["input_tokens"] > 2 * normal["input_tokens"]


def test_expensive_model_raises_cost(make_app):
    _, _, normal = ask(make_app)
    _, _, spike = ask(make_app, LLM_MODEL="standin-large")
    assert spike["input_tokens"] == normal["input_tokens"]
    assert spike["cost_usd"] > 10 * normal["cost_usd"]


def test_new_prompt_makes_things_up_without_any_warning(make_app):
    client, logs = make_app(PROMPT_VERSION="v2")
    response = client.post("/chat", json=QUESTION)
    assert standin.INVENTED_CLAIM in response.json()["answer"]
    assert logs.entries("llm call finished")[0]["prompt_version"] == "v2"
    assert {e["severity"] for e in logs.entries()} == {"INFO"}


def test_old_search_index_gives_low_scores(make_app):
    client, logs = make_app(SEARCH_INDEX="support-v1")
    response = client.post("/chat", json=QUESTION)
    assert response.json()["answer"] == standin.DONT_KNOW
    warning = logs.entries("low retrieval score")[0]
    assert warning["search_index"] == "support-v1"


def test_short_timeout_fails_the_request(make_app):
    client, logs = make_app(LLM_TIMEOUT_MS="1")
    assert client.post("/chat", json=QUESTION).status_code == 504
    assert logs.entries("llm request timed out")[0]["timeout_ms"] == 1


@pytest.mark.parametrize(
    "name, value",
    [("LLM_MODEL", "standin-smal"), ("PROMPT_VERSION", "v9"), ("SEARCH_INDEX", "support-v4")],
)
def test_unknown_name_in_a_setting(make_app, name, value):
    client, logs = make_app(**{name: value})
    assert client.post("/chat", json=QUESTION).status_code == 500
    errors = [e for e in logs.entries() if e.get("error_type") == "ConfigError"]
    assert value in errors[0]["message"]


@pytest.mark.parametrize("name", ["LLM_TIMEOUT_MS", "RETRIEVAL_TOP_K"])
def test_impossible_settings_stop_the_service_starting(make_app, name):
    with pytest.raises(ValueError, match=name):
        make_app(**{name: "0"})


def test_runtime_slow_provider(make_app):
    client, logs = make_app(ADMIN_TOKEN="test-token")
    set_switch(client, llm_slow_ms=1100)
    assert client.post("/chat", json=QUESTION).status_code == 200
    assert logs.entries("slow llm response")[0]["llm_latency_ms"] > 1100


def test_runtime_provider_outage_and_recovery(make_app):
    client, logs = make_app(ADMIN_TOKEN="test-token")
    set_switch(client, llm_error_rate=1)
    assert client.post("/chat", json=QUESTION).status_code == 502
    assert logs.entries()[-2]["error_type"] == "ProviderError"
    client.delete("/admin/chaos", headers=TOKEN)
    assert client.post("/chat", json=QUESTION).status_code == 200


def test_runtime_retrieval_drop_and_cost_spike(make_app):
    client, logs = make_app(ADMIN_TOKEN="test-token")
    client.post("/chat", json=QUESTION)
    set_switch(client, retrieval_score_factor=0.1, history_tokens=5000)
    client.post("/chat", json=QUESTION)
    before, after = logs.entries("llm call finished")
    assert after["input_tokens"] >= before["input_tokens"] + 5000
    assert after["cost_usd"] > before["cost_usd"]
    assert logs.entries("low retrieval score")


def test_chaos_endpoint_is_protected(make_app):
    client, _ = make_app()
    assert client.get("/admin/chaos", headers=TOKEN).status_code == 404
    client, _ = make_app(ADMIN_TOKEN="test-token")
    assert client.get("/admin/chaos", headers={"X-Chaos-Token": "guess"}).status_code == 401
    bad = client.post("/admin/chaos", json={"llm_error_rate": 2}, headers=TOKEN)
    assert bad.status_code == 422


def test_logs_hide_chaos_token_and_customer_text(make_app, capsys):
    client, logs = make_app(ADMIN_TOKEN="test-token")
    set_switch(client, llm_slow_ms=1, llm_error_rate=1, retrieval_score_factor=0)
    client.post("/chat", json={"question": "my secret card number is 4111"})
    client.delete("/admin/chaos", headers=TOKEN)
    printed = capsys.readouterr().out + "\n".join(logs.lines)
    assert json.loads(printed.splitlines()[0])["message"] == "service started"
    for forbidden in ("chaos", "test-token", "4111"):
        assert forbidden not in printed.lower()


def test_docker_requirements_match_pyproject():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    lines = (ROOT / "services/supportloop/requirements.txt").read_text().splitlines()
    pinned = [line for line in lines if line and not line.startswith("#")]
    assert pinned == pyproject["project"]["optional-dependencies"]["supportloop"]


def test_both_services_log_in_the_same_format():
    """Each service has its own copy so it can be built alone. Keep them in step."""
    orders = (ROOT / "services/orders/json_logging.py").read_text()
    supportloop = (ROOT / "services/supportloop/json_logging.py").read_text()
    assert supportloop == orders.replace('("orders", ', '("supportloop", ')
