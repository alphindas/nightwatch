"""The scenario runner against Cloud Run, with fake services. Nothing leaves this machine."""

import asyncio
import sys

import httpx2
import pytest

import chaos.runner
from chaos import gcp
from chaos.scenario import load_scenarios

URL = "https://transactions-abc-uc.a.run.app"


def scenario(name):
    return load_scenarios([name])[0]


async def no_wait(seconds):
    pass


class FakeCloudRun:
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
        return gcp.CloudService(name, URL, token, httpx2.MockTransport(self.handle))

    def steps(self):
        """The calls in order, with runs of ordinary traffic squeezed into one word."""
        steps = []
        for request in self.requests:
            admin = request.url.path in ("/health", "/admin/chaos")
            step = f"{request.method} {request.url.path}" if admin else "traffic"
            if not steps or steps[-1] != step:
                steps.append(step)
        return steps


@pytest.fixture(autouse=True)
def developer_token(monkeypatch):
    monkeypatch.setenv("NIGHTWATCH_ID_TOKEN", "signed-id-token")


def test_every_request_is_signed_and_the_service_is_left_healthy():
    cloud = FakeCloudRun()
    run = asyncio.run(
        gcp.run_gcp_scenario(
            scenario("tx-memory-leak"), {"transactions": cloud.service()}, sleep=no_wait
        )
    )
    assert all(r.headers["authorization"] == "Bearer signed-id-token" for r in cloud.requests)
    assert cloud.steps() == [
        "GET /health",
        "DELETE /admin/chaos",
        "traffic",
        "POST /admin/chaos",
        "traffic",
        "DELETE /admin/chaos",
    ]
    switch = next(r for r in cloud.requests if r.method == "POST" and "admin" in r.url.path)
    assert switch.headers["x-chaos-token"] == "admin-secret"
    ordinary = [r for r in cloud.requests if r.url.path.startswith(("/customers", "/transfers"))]
    assert len(ordinary) == 2 * 160
    assert not any("x-chaos-token" in r.headers for r in ordinary)
    assert run.data_dir is None and run.start < run.break_time < run.end


def test_the_switch_is_turned_off_even_when_something_fails():
    cloud = FakeCloudRun(switch_status=500)
    with pytest.raises(httpx2.HTTPStatusError):
        asyncio.run(
            gcp.run_gcp_scenario(
                scenario("tx-memory-leak"), {"transactions": cloud.service()}, sleep=no_wait
            )
        )
    assert cloud.steps()[-1] == "DELETE /admin/chaos"


def test_refused_token_stops_before_any_traffic():
    cloud = FakeCloudRun(health_status=403)
    with pytest.raises(RuntimeError, match="roles/run.invoker"):
        asyncio.run(
            gcp.run_gcp_scenario(
                scenario("tx-memory-leak"), {"transactions": cloud.service()}, sleep=no_wait
            )
        )
    assert cloud.steps() == ["GET /health"]


def test_token_comes_from_google_when_none_is_given(monkeypatch):
    monkeypatch.delenv("NIGHTWATCH_ID_TOKEN")
    asked = []
    monkeypatch.setattr(
        gcp.id_token, "fetch_id_token", lambda request, audience: asked.append(audience) or "t"
    )
    assert FakeCloudRun().service().headers() == {"Authorization": "Bearer t"}
    assert asked == [URL]


def test_tokens_are_never_sent_over_plain_http():
    with pytest.raises(ValueError, match="https"):
        gcp.CloudService("transactions", "http://localhost:8080")


@pytest.mark.parametrize(
    "name, reason",
    [
        ("tx-bad-currency", "needs a deploy"),
        ("tx-slow-database", "needs a deploy"),  # its harmless deploy is part of the test
        ("sl-dependency-down", "no address for supportloop"),
    ],
)
def test_scenarios_that_cannot_run_in_the_cloud_are_refused(name, reason):
    cloud = FakeCloudRun()
    with pytest.raises(ValueError, match=reason):
        asyncio.run(gcp.run_gcp_scenario(scenario(name), {"transactions": cloud.service()}))
    assert cloud.requests == []


def command(monkeypatch, *arguments, answer="yes", **env):
    for name in ("TRANSACTIONS_URL", "SUPPORTLOOP_URL", "TRANSACTIONS_ADMIN_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    settings = {"GCP_PROJECT_ID": "p", "GCP_REGION": "r", **env}
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", ["runner", "--gcp", *arguments])
    monkeypatch.setattr("builtins.input", lambda prompt: answer)
    return asyncio.run(chaos.runner.main())


READY = {"TRANSACTIONS_URL": URL, "TRANSACTIONS_ADMIN_TOKEN": "admin-secret"}


@pytest.mark.parametrize(
    "arguments, answer, env, message",
    [
        ((), "yes", READY, "name the scenario"),
        (("tx-memory-leak",), "no", READY, "Nothing was sent"),
        (("tx-memory-leak",), "yes", {}, "no address for transactions"),
        (("tx-memory-leak",), "yes", {"TRANSACTIONS_URL": "http://x"}, "https"),
        (("tx-memory-leak",), "yes", {"TRANSACTIONS_URL": URL}, "no admin token"),
    ],
)
def test_command_stops_early(monkeypatch, arguments, answer, env, message):
    async def must_not_run(*_, **__):
        raise AssertionError("ran a scenario")

    monkeypatch.setattr(gcp, "run_gcp_scenario", must_not_run)
    with pytest.raises(SystemExit, match=message):
        command(monkeypatch, *arguments, answer=answer, **env)


def test_command_checks_the_evidence_in_google_cloud(monkeypatch, capsys):
    async def fake_run(chosen, services):
        assert list(services) == ["transactions"]
        now = gcp.datetime.now(gcp.UTC)
        return chaos.runner.ScenarioRun(None, now, now, now)

    async def fake_check(telemetry, run, chosen):
        assert isinstance(telemetry, gcp.GcpTelemetry)
        return ["expected log never appeared"]

    monkeypatch.setattr(gcp, "run_gcp_scenario", fake_run)
    monkeypatch.setattr(gcp, "check_run", fake_check)
    assert command(monkeypatch, "tx-memory-leak", **READY) == 1
    output = capsys.readouterr().out
    assert "FAIL tx-memory-leak" in output
    assert "admin-secret" not in output and "signed-id-token" not in output
