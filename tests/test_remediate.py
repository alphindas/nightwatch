"""Approved fixes. A fake Lambda and a fake STS only: nothing here touches AWS."""

import asyncio

import pytest
from mcp import Client

from nightwatch import remediate
from nightwatch.agents.report import Fix
from nightwatch.common.aws_api import WrongRole
from nightwatch.online.email_report import approval_command
from nightwatch.remediation_mcp.actions import Refused, Remediator, next_memory, previous_version
from nightwatch.remediation_mcp.server import build_server


class FakeSts:
    def __init__(self, role="nightwatch-remediator") -> None:
        self.arn = f"arn:aws:sts::000000000000:assumed-role/{role}/session"

    def get_caller_identity(self):
        return {"Arn": self.arn}


def configuration(version, memory=512, timeout=30, sha="abc", **settings):
    return {
        "Version": version,
        "LastModified": "2026-12-05T10:00:00.000+0000",
        "MemorySize": memory,
        "Timeout": timeout,
        "Role": "runtime",
        "CodeSha256": sha,
        "Environment": {"Variables": settings},
        "RevisionId": f"rev-{version}",
        "LastUpdateStatus": "Successful",
    }


class FakeLambda:
    """Version 1 is healthy, version 2 (live) has a bad setting."""

    def __init__(self) -> None:
        self.versions = {
            "1": configuration("1", DB_TIMEOUT_MS="5000", ADMIN_TOKEN="topsecret"),
            "2": configuration("2", DB_TIMEOUT_MS="50"),
        }
        self.draft = configuration("$LATEST", DB_TIMEOUT_MS="left over")
        self.live = "2"
        self.changes = []

    def get_alias(self, FunctionName, Name):
        return {"FunctionVersion": self.live, "RevisionId": "alias-rev"}

    def list_versions_by_function(self, FunctionName):
        return {"Versions": [self.draft, *self.versions.values()]}

    def get_function_configuration(self, FunctionName, Qualifier=None):
        return self.versions[Qualifier] if Qualifier else self.draft

    def update_alias(self, **arguments):
        self.changes.append(("update_alias", arguments))
        self.live = arguments["FunctionVersion"]

    def update_function_configuration(self, **arguments):
        self.changes.append(("update_function_configuration", arguments))
        self.draft = {
            **self.draft,
            "MemorySize": arguments["MemorySize"],
            "Environment": arguments["Environment"],
        }

    def publish_version(self, **arguments):
        self.changes.append(("publish_version", arguments))
        self.versions["3"] = {**self.draft, "Version": "3"}
        return {"Version": "3"}


def remediator(functions):
    return Remediator("ap-southeast-2", functions, FakeSts(), sleep=lambda seconds: None)


def run(functions, action, answer="yes", expect="", healths=("500 error", "200 ok")):
    seen = list(healths)

    async def go():
        async with Client(build_server(remediator(functions))) as client:
            return await remediate.run(
                client,
                "transactions",
                action,
                expect,
                health=lambda service: seen.pop(0),
                ask=lambda prompt: answer,
            )

    return asyncio.run(go())


def test_the_server_has_exactly_three_tools():
    async def names():
        async with Client(build_server(remediator(FakeLambda()))) as client:
            return sorted(tool.name for tool in (await client.list_tools()).tools)

    assert asyncio.run(names()) == ["list_versions", "rollback_to_previous", "scale_up"]


@pytest.mark.parametrize("role", ["nightwatch-investigator", "AccountFullAccessRole"])
def test_any_other_role_is_refused(role, capsys, monkeypatch):
    with pytest.raises(WrongRole):
        Remediator("ap-southeast-2", FakeLambda(), FakeSts(role))
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    assert asyncio.run(remediate.main(["transactions", "rollback"], sts=FakeSts(role))) == 1
    assert "Refused" in capsys.readouterr().out


def test_rollback_shows_the_change_asks_then_moves_live(capsys):
    functions = FakeLambda()
    assert run(functions, "rollback", expect="transactions-00001") == 0
    assert functions.live == "1"
    assert [name for name, _ in functions.changes] == ["update_alias"]
    assert functions.changes[0][1]["RevisionId"] == "alias-rev"
    out = capsys.readouterr().out
    for part in (
        "from version 2",
        "setting DB_TIMEOUT_MS: '50' -> '5000'",
        "live version: 2 -> 1",
        "/health: 500 error -> 200 ok",
    ):
        assert part in out
    assert "topsecret" not in out


@pytest.mark.parametrize("answer", ["", "y", "YES", "no"])
@pytest.mark.parametrize("action", ["rollback", "scale_up"])
def test_nothing_changes_without_yes(action, answer):
    functions = FakeLambda()
    assert run(functions, action, answer=answer) == 1
    assert functions.changes == []


def test_a_rollback_that_is_not_what_the_report_asked_for_is_refused(capsys):
    functions = FakeLambda()
    assert run(functions, "rollback", expect="transactions-00007") == 1
    assert "report asked for" in capsys.readouterr().out
    assert functions.changes == []


def test_if_live_moved_since_the_person_looked_nothing_happens():
    functions = FakeLambda()
    with pytest.raises(Refused, match="live is now"):
        remediator(functions).rollback_to_previous("transactions", "1", "0")
    with pytest.raises(Refused, match="previous version is 1"):
        remediator(functions).rollback_to_previous("transactions", "2", "2")
    assert functions.changes == []


def test_scale_up_raises_memory_one_step_and_keeps_the_live_settings(capsys):
    functions = FakeLambda()
    assert run(functions, "scale_up") == 0
    assert functions.live == "3"
    update = functions.changes[0][1]
    assert update["MemorySize"] == 1024
    assert update["Environment"] == {"Variables": {"DB_TIMEOUT_MS": "50"}}  # not the draft's
    assert "512 MB -> 1024 MB" in capsys.readouterr().out


def test_scale_up_is_refused_if_the_draft_has_other_code():
    functions = FakeLambda()
    functions.draft["CodeSha256"] = "other"
    with pytest.raises(Refused, match="CodeSha256"):
        remediator(functions).scale_up("transactions", "2", 1024)
    assert functions.changes == []


@pytest.mark.parametrize("method", ["list_versions", "rollback_to_previous", "scale_up"])
def test_only_the_two_apps_are_allowed(method):
    extra = {"list_versions": (), "rollback_to_previous": ("2", "1"), "scale_up": ("2", 1024)}
    with pytest.raises(Refused, match="allow-list"):
        getattr(remediator(FakeLambda()), method)("nightwatch", *extra[method])


def test_the_limits_of_the_two_actions():
    assert previous_version(["1", "9", "10"], "10") == "9"
    assert [next_memory(m) for m in (128, 512, 700)] == [256, 1024, 1024]
    with pytest.raises(Refused):
        previous_version(["1"], "1")
    with pytest.raises(Refused):
        next_memory(2048)


def test_the_email_command_is_built_only_from_checked_pieces():
    good = Fix(action="rollback", service="transactions", revision="transactions-00001")
    assert approval_command(good).endswith(
        "nightwatch.remediate transactions rollback --expect-revision transactions-00001"
    )
    assert approval_command(Fix(action="scale_up", service="supportloop")).endswith("scale_up")
    for bad in (
        good.model_copy(update={"revision": "transactions-00001; rm -rf ~"}),
        good.model_copy(update={"revision": "$(whoami)"}),
        good.model_copy(update={"service": "nightwatch"}),
        Fix(action="escalate", service="transactions"),
    ):
        assert approval_command(bad) == ""


def test_a_refusal_from_the_server_is_shown_not_raised(capsys):
    functions = FakeLambda()
    functions.draft["Timeout"] = 5
    assert run(functions, "scale_up") == 1
    assert "different Timeout" in capsys.readouterr().out
    assert functions.changes == []


def test_health_is_a_signed_get_of_the_url_on_live():
    from botocore.credentials import Credentials

    asked = []

    class Session:
        def get_credentials(self):
            return Credentials("AKIAEXAMPLE", "secret", "token")

    class Urls:
        def get_function_url_config(self, FunctionName, Qualifier):
            asked.append((FunctionName, Qualifier))
            return {"FunctionUrl": "https://example.invalid/"}

    class Reply:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout):
        asked.append((request.full_url, "AWS4-HMAC-SHA256" in request.headers["Authorization"]))
        return Reply()

    health = remediate.health_checker("ap-southeast-2", Urls(), Session(), opener)
    assert health("transactions") == "200 ok"
    assert asked == [("transactions", "live"), ("https://example.invalid/health", True)]
