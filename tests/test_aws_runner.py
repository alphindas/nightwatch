"""The scenario runner against Lambda, with fake services and a fake you. Nothing leaves this
machine."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from botocore.credentials import Credentials

import chaos.runner
from chaos import aws
from chaos.scenario import load_scenarios
from nightwatch.common import aws_api
from nightwatch.common.telemetry import Deploy
from tests.sigv4_check import expected_signature

URL = "https://abc.lambda-url.ap-southeast-2.on.aws"
REGION = "ap-southeast-2"
HEALTHY = {
    "QUERIES_PER_REQUEST": "8",
    "MEMORY_WARN_MB": "150",
    "DB_POOL_SIZE": "10",
    "RUNTIME_FLAGS_PARAMETER": "(from parameter)",
}


def scenario(name):
    return load_scenarios([name])[0]


async def no_wait(seconds):
    pass


class FakeFunction:
    def __init__(self, health_status=200, switch_status=200):
        self.requests = []
        self.health_status = health_status
        self.switch_status = switch_status

    def handle(self, request):
        self.requests.append(request)
        if request.url.path == "/health":
            return httpx2.Response(self.health_status)
        if request.method == "POST" and request.url.path == "/admin/chaos":
            return httpx2.Response(self.switch_status, json={})
        return httpx2.Response(200, json={})

    def service(self, name="transactions", token="admin-secret"):
        auth = aws.SignedBy(Credentials("AKIDEXAMPLE", "not-a-secret", "session"), REGION)
        return aws.LambdaService(name, URL, token, auth, httpx2.MockTransport(self.handle))

    def steps(self):
        steps = []
        for request in self.requests:
            admin = request.url.path in ("/health", "/admin/chaos")
            step = f"{request.method} {request.url.path}" if admin else "traffic"
            if not steps or steps[-1] != step:
                steps.append(step)
        return steps


class Account:
    """The published versions and the alias, as the telemetry backend would report them."""

    def __init__(self, settings=HEALTHY):
        self.versions = [dict(settings)]
        self.live = 1

    def publish(self, **changes):
        self.versions.append({**self.versions[self.live - 1], **changes})
        self.live = len(self.versions)

    async def get_deploys(self, service, limit=10):
        start = datetime(2026, 12, 4, tzinfo=UTC)
        return [
            Deploy(
                service,
                f"{service}-{number:05d}",
                start + timedelta(minutes=number),
                "",
                settings,
                serving=number == self.live,
            )
            for number, settings in enumerate(self.versions, 1)
        ][::-1][:limit]


class You:
    """Answers each pause by doing the next thing in the list."""

    def __init__(self, *actions):
        self.actions = list(actions)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        action = self.actions.pop(0)
        return action() or "" if callable(action) else action


def run(name, function, account=None, you=None):
    return asyncio.run(
        aws.run_aws_scenario(
            scenario(name),
            {"transactions": function.service()},
            account or Account(),
            sleep=no_wait,
            ask=you or You(),
        )
    )


# ---------- signing ----------


def test_every_request_is_signed_by_the_lab_role_body_included():
    function = FakeFunction()
    run("tx-memory-leak", function)
    post = next(r for r in function.requests if r.method == "POST")
    assert post.content  # a signature over a body, not only over the address
    for request in (function.requests[0], post):
        signature, sent = expected_signature(request, "not-a-secret", REGION)
        assert sent["Signature"] == signature
    assert all("authorization" in r.headers for r in function.requests)
    assert post.headers["x-chaos-token"] == "admin-secret"


# ---------- traffic ----------


def test_memory_scenarios_send_one_request_at_a_time_to_transactions_only():
    services = {"transactions": None, "supportloop": None}
    for name, requests in (("tx-memory-leak", 200), ("tx-unbounded-cache", 400)):
        loads = aws.loads_for(scenario(name), services)
        assert list(loads) == ["transactions"]
        assert (loads["transactions"].requests, loads["transactions"].concurrency) == (requests, 1)


def test_no_scenario_asks_for_more_copies_than_the_account_has():
    for chosen in load_scenarios():
        loads = aws.loads_for(chosen, {"transactions": None, "supportloop": None})
        chats = loads["supportloop"].concurrency if "supportloop" in loads else 0
        # each chat may also be using a copy of transactions
        assert loads["transactions"].concurrency + 2 * chats <= 10, chosen.id
        if chosen.traffic:
            assert chosen.id in aws.AWS_SCENARIO_LOAD, chosen.id


def test_a_switch_scenario():
    function = FakeFunction()
    result = run("tx-memory-leak", function)
    assert function.steps() == [
        "GET /health",
        "DELETE /admin/chaos",
        "GET /health",  # warm up
        "traffic",
        "POST /admin/chaos",
        "traffic",
        "DELETE /admin/chaos",
    ]
    assert (
        sum(r.url.path.startswith(("/customers", "/transfers")) for r in function.requests) == 400
    )
    assert result.data_dir is None and result.start < result.break_time < result.end


def test_the_switch_is_turned_off_even_when_something_fails():
    function = FakeFunction(switch_status=500)
    with pytest.raises(httpx2.HTTPStatusError):
        run("tx-memory-leak", function)
    assert function.steps()[-1] == "DELETE /admin/chaos"


# ---------- pausing for a deploy ----------


def test_a_deploy_scenario_waits_for_you_and_checks_what_you_did(capsys):
    function, account = FakeFunction(), Account()
    traffic_when_asked = []

    def asked_to_deploy_but_do_it_wrong():
        traffic_when_asked.append(len(function.requests))

    def deploy_properly():
        account.publish(DB_POOL_SIZE="1")

    def roll_back():
        account.live = 1

    you = You(asked_to_deploy_but_do_it_wrong, deploy_properly, roll_back)
    result = run("tx-pool-too-small", function, account, you)

    assert "DB_POOL_SIZE=1" in you.prompts[0]
    assert "not right yet: DB_POOL_SIZE is 10, expected 1" in capsys.readouterr().out
    assert "back at version 1" in you.prompts[-1]
    assert account.live == 1 and you.actions == []
    assert traffic_when_asked[0] > 100  # the healthy traffic had already been sent
    assert "POST /admin/chaos" not in function.steps()
    assert result.start < result.break_time < result.end


def test_a_deploy_that_changes_something_else_too_is_not_accepted(capsys):
    account = Account()
    you = You(lambda: account.publish(DB_POOL_SIZE="1", DB_TIMEOUT_MS="50"), "stop", "")

    def put_back():
        account.live = 1

    you.actions[2] = put_back
    with pytest.raises(aws.Stopped):
        run("tx-pool-too-small", FakeFunction(), account, you)
    assert "DB_TIMEOUT_MS is 50, expected (not set)" in capsys.readouterr().out
    assert "ROLL BACK" in you.prompts[-1]  # even after stopping


def test_a_harmless_deploy_comes_before_the_healthy_traffic():
    function, account = FakeFunction(), Account()
    seen = []

    def deploy():
        seen.append(function.steps())
        account.publish(QUERY_CACHE_MAX_ENTRIES="60")

    def roll_back():
        account.live = 1

    run("tx-slow-database", function, account, You(deploy, roll_back))

    assert "traffic" not in seen[0]
    assert "POST /admin/chaos" in function.steps()


@pytest.mark.parametrize(
    "settings, message",
    [
        ({"MEMORY_WARN_MB": "150"}, "QUERIES_PER_REQUEST must be set to 8"),
        ({**HEALTHY, "DB_POOL_SIZE": "1"}, "DB_POOL_SIZE is 1, the healthy value is 10"),
        ({**HEALTHY, "ADMIN_TOKEN": "(hidden)"}, "use ADMIN_TOKEN_PARAMETER"),
        ({k: v for k, v in HEALTHY.items() if k != "RUNTIME_FLAGS_PARAMETER"}, "only one"),
    ],
)
def test_a_run_never_starts_from_wrong_settings(settings, message):
    function = FakeFunction()
    with pytest.raises(ValueError, match=message):
        run("tx-memory-leak", function, Account(settings))
    assert "traffic" not in function.steps()


# ---------- who may run it ----------


def test_a_refused_call_stops_before_any_traffic():
    function = FakeFunction(health_status=403)
    with pytest.raises(RuntimeError, match="lambda:InvokeFunctionUrl"):
        run("tx-memory-leak", function)
    assert function.steps() == ["GET /health"]


class FakeSession:
    def __init__(self, role):
        self.arn = f"arn:aws:sts::123456789012:assumed-role/{role}/session"

    def client(self, name):
        return self

    def get_caller_identity(self):
        return {"Arn": self.arn}

    def get_credentials(self):
        return "credentials"


def test_traffic_is_only_signed_by_the_lab_role():
    assert aws.lab_auth(REGION, FakeSession("nightwatch-lab")).credentials == "credentials"
    for role in ("AccountFullAccessRole", "nightwatch-investigator"):
        with pytest.raises(aws_api.WrongRole, match=role):
            aws.lab_auth(REGION, FakeSession(role))


def test_a_missing_lab_profile_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.delenv("NIGHTWATCH_LAB_PROFILE", raising=False)
    with pytest.raises(aws_api.WrongRole, match="infra/aws/README.md"):
        aws.lab_auth(REGION)


@pytest.mark.parametrize(
    "arguments, env, message",
    [
        ((), {}, "name the scenario"),
        (("tx-memory-leak",), {"AWS_REGION": ""}, "set AWS_REGION"),
        (("tx-memory-leak",), {}, "no address for transactions"),
        (("tx-memory-leak",), {"TRANSACTIONS_URL": "http://x"}, "https"),
        (("tx-memory-leak",), {"TRANSACTIONS_URL": URL}, "no admin token"),
        (
            ("tx-memory-leak",),
            {"TRANSACTIONS_URL": URL, "TRANSACTIONS_ADMIN_TOKEN": "t"},
            "Nothing was sent",
        ),
    ],
)
def test_command_stops_early(monkeypatch, arguments, env, message):
    for name in ("TRANSACTIONS_URL", "SUPPORTLOOP_URL", "TRANSACTIONS_ADMIN_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {"AWS_REGION": REGION, **env}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(aws, "lab_auth", lambda region: None)
    monkeypatch.setattr(aws, "AwsTelemetry", lambda region: None)
    monkeypatch.setattr(sys, "argv", ["runner", "--aws", *arguments])
    monkeypatch.setattr("builtins.input", lambda prompt: "no")
    with pytest.raises(SystemExit, match=message):
        asyncio.run(chaos.runner.main())
