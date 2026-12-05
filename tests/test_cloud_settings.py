"""Several copies of a service sharing one switch, as on Lambda. A dictionary stands in for
Parameter Store, except in one test that checks the requests against the real AWS shapes."""

import json
import logging
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber
from fastapi.testclient import TestClient

from services.supportloop import cloud_settings as supportloop_settings
from services.supportloop.main import create_app as create_supportloop
from services.transactions import cloud_settings
from services.transactions.chaos import Chaos
from services.transactions.main import create_app
from tests.log_collector import Collector

ROOT = Path(__file__).resolve().parent.parent
FLAGS = "/transactions/runtime-flags"
TOKEN = {"X-Chaos-Token": "from-the-store"}
TRANSFER = "/transfers/TRF-1001"


class ParameterNotFound(Exception):
    pass


class FakeStore:
    class exceptions:
        ParameterNotFound = ParameterNotFound

    def __init__(self, values):
        self.values = dict(values)
        self.reads = []
        self.broken = False

    def get_parameter(self, Name, WithDecryption=False):
        self.reads.append(Name)
        if self.broken:
            raise TimeoutError
        if Name not in self.values:
            raise ParameterNotFound
        return {"Parameter": {"Value": self.values[Name]}}

    def put_parameter(self, Name, Value, Type, Overwrite):
        if self.broken:
            raise TimeoutError
        self.values[Name] = Value


@pytest.fixture
def lab(monkeypatch):
    """Build copies of transactions that share one store. The 5 second wait is switched off."""
    for name in ("ADMIN_TOKEN", "QUERIES_PER_REQUEST", "DB_POOL_SIZE", "K_REVISION", "K_SERVICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    monkeypatch.setenv("ADMIN_TOKEN_PARAMETER", "/transactions/admin-token")
    monkeypatch.setenv("RUNTIME_FLAGS_PARAMETER", FLAGS)
    monkeypatch.setattr(cloud_settings, "REFRESH_SECONDS", 0)
    store = FakeStore({"/transactions/admin-token": "from-the-store"})
    collector = Collector()

    def copy():
        client = TestClient(create_app(parameter_store=store))
        logging.getLogger("transactions").addHandler(collector)
        return client

    yield store, copy, collector
    logging.getLogger("transactions").removeHandler(collector)


def leaked(client):
    return client.get("/admin/chaos", headers=TOKEN).json()["leaked_kb"]


def test_a_switch_reaches_every_copy_and_reset_frees_each_ones_memory(lab):
    _, copy, _ = lab
    first, second = copy(), copy()
    assert second.get(TRANSFER).status_code == 200

    assert first.post("/admin/chaos", json={"error_rate": 1}, headers=TOKEN).status_code == 200
    assert second.get(TRANSFER).status_code == 503  # it never received the switch itself

    first.post("/admin/chaos", json={"error_rate": 0, "leak_kb": 10}, headers=TOKEN)
    second.get(TRANSFER)
    assert leaked(second) == 10

    first.delete("/admin/chaos", headers=TOKEN)
    assert second.get(TRANSFER).status_code == 200
    assert leaked(second) == 0


def test_a_change_builds_on_what_other_copies_set(lab):
    _, copy, _ = lab
    first, second = copy(), copy()
    first.post("/admin/chaos", json={"slow_ms": 7}, headers=TOKEN)
    reply = second.post("/admin/chaos", json={"leak_kb": 3}, headers=TOKEN).json()
    assert (reply["slow_ms"], reply["leak_kb"]) == (7, 3)


def test_the_store_is_read_at_most_every_few_seconds():
    store = FakeStore({})
    now = [100.0]
    flags = cloud_settings.SharedFlags(Chaos(), store, FLAGS, clock=lambda: now[0])
    for later in (0, 1, 4.9):
        now[0] = 100 + later
        flags.refresh()
    assert len(store.reads) == 1
    now[0] = 105
    flags.refresh()
    assert len(store.reads) == 2


def test_a_broken_store_does_not_break_requests_or_name_the_lab(lab):
    store, copy, logs = lab
    client = copy()
    client.post("/admin/chaos", json={"error_rate": 1}, headers=TOKEN)
    client.get(TRANSFER)
    store.broken = True

    assert client.get(TRANSFER).status_code == 503  # the last values are kept
    (warning, *_) = logs.entries("settings refresh failed")
    assert warning["error_type"] == "TimeoutError"
    assert "chaos" not in "\n".join(logs.lines).lower()
    assert client.delete("/admin/chaos", headers=TOKEN).status_code == 502  # told, not hidden


def test_the_password_comes_from_the_store(lab):
    _, copy, _ = lab
    client = copy()
    assert client.get("/admin/chaos", headers=TOKEN).status_code == 200
    assert client.get("/admin/chaos", headers={"X-Chaos-Token": "guess"}).status_code == 401


def test_supportloop_copies_share_a_switch_too(monkeypatch):
    for name in ("ADMIN_TOKEN", "TRANSACTIONS_AUTH", "TRANSACTIONS_URL", "ADMIN_TOKEN_PARAMETER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ADMIN_TOKEN", "from-the-store")
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    monkeypatch.setenv("RUNTIME_FLAGS_PARAMETER", "/supportloop/runtime-flags")
    monkeypatch.setattr(supportloop_settings, "REFRESH_SECONDS", 0)
    store = FakeStore({})
    first, second = (TestClient(create_supportloop(parameter_store=store)) for _ in range(2))
    question = {"question": "How do I reset my password?"}

    first.post("/admin/chaos", json={"llm_error_rate": 1}, headers=TOKEN)
    assert second.post("/chat", json=question).status_code == 502
    first.delete("/admin/chaos", headers=TOKEN)
    assert second.post("/chat", json=question).status_code == 200


def test_without_parameter_names_aws_is_never_touched(monkeypatch):
    for name in ("ADMIN_TOKEN_PARAMETER", "RUNTIME_FLAGS_PARAMETER"):
        monkeypatch.delenv(name, raising=False)
    store = FakeStore({})
    client = TestClient(create_app(parameter_store=store))
    client.get(TRANSFER)
    assert store.reads == []


def test_the_requests_match_the_real_aws_api():
    client = boto3.session.Session(
        aws_access_key_id="test", aws_secret_access_key="test", region_name="ap-southeast-2"
    ).client("ssm")
    stub = Stubber(client)
    stub.add_client_error(
        "get_parameter", service_error_code="ParameterNotFound", expected_params={"Name": FLAGS}
    )
    value = json.dumps({"flags": Chaos().current.model_dump(), "reset": ""})
    stub.add_response(
        "put_parameter",
        {"Version": 1},
        {"Name": FLAGS, "Value": value, "Type": "String", "Overwrite": True},
    )
    stub.add_response(
        "get_parameter",
        {"Parameter": {"Value": "secret"}},
        {"Name": "/transactions/admin-token", "WithDecryption": True},
    )
    stub.activate()
    flags = cloud_settings.SharedFlags(Chaos(), client, FLAGS)

    flags.refresh()  # not written yet: not an error
    flags.save()
    assert cloud_settings.read_secret(client, "/transactions/admin-token") == "secret"
    stub.assert_no_pending_responses()


def test_both_services_keep_the_same_copy():
    transactions = (ROOT / "services/transactions/cloud_settings.py").read_text()
    assert (ROOT / "services/supportloop/cloud_settings.py").read_text() == transactions


@pytest.mark.parametrize("service", ["transactions", "supportloop"])
def test_images_carry_the_pinned_lambda_adapter(service):
    dockerfile = (ROOT / f"services/{service}/Dockerfile").read_text()
    assert "public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter" in dockerfile
    assert "AWS_LWA_READINESS_CHECK_PATH=/health" in dockerfile
    assert "PORT=8080" in dockerfile
