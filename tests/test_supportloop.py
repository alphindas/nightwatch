import hashlib
import hmac
import importlib
import json
import logging
import tomllib
from pathlib import Path

import httpx2
import pytest
from botocore.credentials import Credentials
from botocore.exceptions import NoCredentialsError
from fastapi.testclient import TestClient
from google.auth.exceptions import DefaultCredentialsError

from services.supportloop import standin, transactions_client
from services.supportloop.main import create_app
from services.supportloop.wrapper import cost_usd
from tests.log_collector import Collector

ROOT = Path(__file__).resolve().parent.parent
QUESTION = {"question": "How do I reset my password?"}
TOKEN = {"X-Chaos-Token": "test-token"}
SETTINGS = [
    "K_SERVICE",
    "K_REVISION",
    "AWS_LAMBDA_FUNCTION_NAME",
    "AWS_LAMBDA_FUNCTION_VERSION",
    "AWS_REGION",
    "LLM_MODEL",
    "LLM_TIMEOUT_MS",
    "PROMPT_VERSION",
    "RETRIEVAL_TOP_K",
    "SEARCH_INDEX",
    "TRANSACTIONS_URL",
    "TRANSACTIONS_TIMEOUT_MS",
    "TRANSACTIONS_AUTH",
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
        "Where is my transfer?",
        "Why was I charged twice?",
        "I lost my card, what do I do?",
        "How do I reset my card PIN?",
        "Where can I download my statement?",
        "What fees do you charge for transfers?",
        "How do I change my daily limit?",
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


def bank_app(make_app, monkeypatch, transactions_env=None, **env):
    """SupportLoop wired to a real transactions app, without a network."""
    from services.transactions.main import create_app as create_transactions

    for name in ("DB_TIMEOUT_MS", "DEFAULT_CURRENCY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (transactions_env or {}).items():
        monkeypatch.setenv(name, value)
    transport = httpx2.ASGITransport(app=create_transactions())
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    client = TestClient(create_app(transactions_transport=transport))
    _, logs = make_app()  # attaches the log collector
    return client, logs


def chat(client, question, **ids):
    return client.post("/chat", json={"question": question, **ids})


def test_answers_where_is_my_transfer(make_app, monkeypatch):
    client, logs = bank_app(make_app, monkeypatch)
    response = chat(client, "Where is my transfer?", transfer_id="TRF-1001")
    assert "Transfer TRF-1001 of 2500.00 INR is pending" in response.json()["answer"]
    assert logs.entries("transactions call finished")


def test_answers_why_was_i_charged_twice(make_app, monkeypatch):
    client, _ = bank_app(make_app, monkeypatch)
    answer = chat(client, "Why was I charged twice?", customer_id="cust-002").json()["answer"]
    assert "pending hold" in answer
    assert answer.count("499.00 INR") == 2


def test_general_questions_do_not_call_the_transactions_service(make_app, monkeypatch):
    client, logs = bank_app(make_app, monkeypatch)
    chat(client, "How do I reset my password?", customer_id="cust-001")
    assert not logs.entries("transactions call finished")


@pytest.mark.parametrize(
    "transactions_env, status, upstream",
    [({"DB_TIMEOUT_MS": "1"}, 502, 503), ({"DEFAULT_CURRENCY": "INRR"}, 502, 500)],
)
def test_transactions_failure_shows_up_in_supportloop(
    make_app, monkeypatch, transactions_env, status, upstream
):
    client, logs = bank_app(make_app, monkeypatch, transactions_env)
    response = chat(client, "Why was I charged twice?", customer_id="cust-002")
    assert response.status_code == status
    error = logs.entries("transactions request failed")[0]
    assert error["upstream_status"] == upstream
    assert error["dependency"] == "transactions-api"


def test_unreachable_transactions_service(make_app):
    client, logs = make_app(TRANSACTIONS_URL="http://127.0.0.1:1")
    assert chat(client, "Where is my transfer?", transfer_id="TRF-1001").status_code == 502
    assert logs.entries("transactions request failed")[0]["error_type"] == "ConnectionError"


def test_slow_transactions_service_times_out(make_app, monkeypatch):
    client, logs = bank_app(make_app, monkeypatch, TRANSACTIONS_TIMEOUT_MS="1")
    assert chat(client, "Where is my transfer?", transfer_id="TRF-1001").status_code == 504
    assert logs.entries("transactions request timed out")[0]["timeout_ms"] == 1


@pytest.mark.parametrize(
    "ids", [{"customer_id": "../admin/chaos"}, {"transfer_id": "TRF-1001/../x"}]
)
def test_ids_that_could_change_the_url_are_refused(make_app, ids):
    client, _ = make_app()
    assert chat(client, "Where is my transfer?", **ids).status_code == 422


def test_account_facts_are_not_logged(make_app, monkeypatch):
    client, logs = bank_app(make_app, monkeypatch)
    chat(client, "Why was I charged twice?", customer_id="cust-002")
    assert not [
        line
        for line in logs.lines
        if '"service": "supportloop"' in line and ("499" in line or "cust-002" in line)
    ]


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
    transactions = (ROOT / "services/transactions/json_logging.py").read_text()
    supportloop = (ROOT / "services/supportloop/json_logging.py").read_text()
    assert supportloop == transactions.replace('("transactions", ', '("supportloop", ')


# ---------- calling the private transactions service ----------

PRIVATE_URL = "https://transactions-abc-uc.a.run.app"
SIGNED = {"TRANSACTIONS_URL": PRIVATE_URL + "/", "TRANSACTIONS_AUTH": "id_token"}


def recording_app(make_app, monkeypatch, status=200, token_error=None, **env):
    """SupportLoop with a fake Google token source and a fake transactions service."""
    audiences, calls = [], []

    def fake_token(request, audience):
        audiences.append(audience)
        if token_error:
            raise token_error
        return "signed-id-token"

    def transactions(request):
        calls.append(request)
        body = {"id": "TRF-1001", "amount": 1, "currency": "INR", "status": "ok", "note": "n"}
        return httpx2.Response(status, json=body)

    monkeypatch.setattr(transactions_client.id_token, "fetch_id_token", fake_token)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    client = TestClient(create_app(transactions_transport=httpx2.MockTransport(transactions)))
    _, logs = make_app()  # attaches the log collector
    response = chat(client, "Where is my transfer?", transfer_id="TRF-1001")
    return response, calls, audiences, logs


def test_local_mode_sends_no_token(make_app, monkeypatch):
    response, calls, audiences, _ = recording_app(make_app, monkeypatch)
    assert response.status_code == 200
    assert audiences == []
    assert "authorization" not in calls[0].headers


def test_private_service_gets_a_token_made_for_it(make_app, monkeypatch):
    response, calls, audiences, logs = recording_app(make_app, monkeypatch, **SIGNED)
    assert response.status_code == 200
    assert audiences == [PRIVATE_URL]  # the service's own address, no path
    assert calls[0].headers["authorization"] == "Bearer signed-id-token"
    assert str(calls[0].url) == f"{PRIVATE_URL}/transfers/TRF-1001"
    assert not [line for line in logs.lines if "signed-id-token" in line]


def test_no_token_available(make_app, monkeypatch):
    response, calls, _, logs = recording_app(
        make_app, monkeypatch, token_error=DefaultCredentialsError("no metadata"), **SIGNED
    )
    assert response.status_code == 502
    assert calls == []  # never call without proof of who we are
    assert logs.entries("transactions request failed")[0]["error_type"] == "AuthError"


def test_missing_invoker_role_shows_as_403(make_app, monkeypatch):
    response, _, _, logs = recording_app(make_app, monkeypatch, status=403, **SIGNED)
    assert response.status_code == 502
    assert logs.entries("transactions request failed")[0]["upstream_status"] == 403


@pytest.mark.parametrize(
    "env, message",
    [
        ({"TRANSACTIONS_AUTH": "password"}, "none, id_token or sigv4"),
        ({"TRANSACTIONS_AUTH": "id_token", "TRANSACTIONS_URL": "http://x"}, "https"),
        ({"TRANSACTIONS_AUTH": "sigv4", "TRANSACTIONS_URL": "http://x"}, "https"),
        ({"TRANSACTIONS_AUTH": "sigv4", "TRANSACTIONS_URL": "https://x"}, "AWS_REGION"),
    ],
)
def test_unsafe_auth_settings_stop_the_service_starting(make_app, env, message):
    with pytest.raises(ValueError, match=message):
        make_app(**env)


# ---------- the same, on AWS: a signed request ----------

FUNCTION_URL = "https://abc123.lambda-url.ap-southeast-2.on.aws"
SIGV4 = {
    "TRANSACTIONS_URL": FUNCTION_URL + "/",
    "TRANSACTIONS_AUTH": "sigv4",
    "AWS_REGION": "ap-southeast-2",
}


class FakeSession:
    def __init__(self, credentials=None, error=None):
        self.credentials, self.error = credentials, error

    def get_credentials(self):
        if self.error:
            raise self.error
        return self.credentials


def use_credentials(monkeypatch, **session):
    monkeypatch.setattr(transactions_client, "aws_session", lambda: FakeSession(**session))


def expected_signature(request, secret, region):
    """AWS Signature Version 4, worked out again by hand from the request that was SENT."""
    sent = dict(
        part.split("=", 1)
        for part in request.headers["authorization"].removeprefix("AWS4-HMAC-SHA256 ").split(", ")
    )
    names = sent["SignedHeaders"].split(";")
    date = request.headers["x-amz-date"]
    scope = f"{date[:8]}/{region}/lambda/aws4_request"
    canonical = "\n".join(
        [
            request.method,
            request.url.raw_path.decode(),
            "",  # no query string
            "".join(f"{name}:{request.headers[name]}\n" for name in names),
            sent["SignedHeaders"],
            hashlib.sha256(request.content).hexdigest(),
        ]
    )
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = f"AWS4{secret}".encode()
    for part in scope.split("/"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest(), sent


def test_the_request_that_is_sent_carries_a_correct_signature(make_app, monkeypatch):
    credentials = Credentials("AKIDEXAMPLE", "not-a-real-secret", "session-token")
    use_credentials(monkeypatch, credentials=credentials)

    response, calls, audiences, logs = recording_app(make_app, monkeypatch, **SIGV4)

    assert response.status_code == 200
    assert audiences == []  # no Google token involved
    request = calls[0]
    assert str(request.url) == f"{FUNCTION_URL}/transfers/TRF-1001"
    signature, sent = expected_signature(request, "not-a-real-secret", "ap-southeast-2")
    assert sent["Signature"] == signature
    assert sent["Credential"].startswith("AKIDEXAMPLE/")
    assert sent["Credential"].endswith("/ap-southeast-2/lambda/aws4_request")
    assert sent["SignedHeaders"] == "host;x-amz-date;x-amz-security-token"
    assert request.headers["x-amz-security-token"] == "session-token"
    printed = "\n".join(logs.lines)
    for secret in ("not-a-real-secret", "session-token", sent["Signature"]):
        assert secret not in printed


@pytest.mark.parametrize("session", [{}, {"error": NoCredentialsError()}])
def test_no_aws_credentials(make_app, monkeypatch, session):
    use_credentials(monkeypatch, **session)

    response, calls, _, logs = recording_app(make_app, monkeypatch, **SIGV4)

    assert response.status_code == 502
    assert calls == []  # never call without proof of who we are
    assert logs.entries("transactions request failed")[0]["error_type"] == "AuthError"


@pytest.mark.parametrize("service", ["supportloop", "transactions"])
def test_lambda_gives_the_service_its_name_and_version(monkeypatch, service):
    for name in ("K_SERVICE", "K_REVISION", "TRANSACTIONS_AUTH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", f"{service}-fn")
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_VERSION", "3")
    config = importlib.import_module(f"services.{service}.config").load_config()
    assert (config.service, config.revision) == (f"{service}-fn", "3")
