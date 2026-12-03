"""Item 7: the command-line entry points and the Google helpers."""

import asyncio
import json
import sys
from datetime import UTC, datetime

import httpx2
import pytest

import chaos.runner
from evals import scoreboard
from nightwatch.agents import single_agent
from nightwatch.common import google_api


def set_arguments(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["program", *arguments])


def test_chaos_command_runs_a_scenario_then_the_agent_command_reads_it(
    tmp_path, monkeypatch, capsys
):
    set_arguments(monkeypatch, "tx-bad-currency", "--out", str(tmp_path))
    assert asyncio.run(chaos.runner.main()) == 0
    assert "ok   tx-bad-currency (0 lines hidden)" in capsys.readouterr().out

    (data_dir,) = tmp_path.glob("*/tx-bad-currency")
    set_arguments(
        monkeypatch,
        "--data-dir",
        str(data_dir),
        "--service",
        "transactions",
        "--summary",
        "Customers cannot see their transaction list.",
    )
    asyncio.run(single_agent.main())
    output = capsys.readouterr().out
    assert "FAKE model" in output
    assert "# Incident report: transactions" in output


def test_chaos_command_reports_a_scenario_that_did_not_reproduce(tmp_path, monkeypatch, capsys):
    async def broken_check(*_):
        return ["expected log never appeared"]

    monkeypatch.setattr(chaos.runner, "check_run", broken_check)
    set_arguments(monkeypatch, "tx-bad-currency", "--out", str(tmp_path))
    assert asyncio.run(chaos.runner.main()) == 1
    assert "FAIL tx-bad-currency" in capsys.readouterr().out


def test_scoreboard_command_shows_the_newest_results(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(scoreboard, "RESULTS_DIR", tmp_path)
    set_arguments(monkeypatch)
    with pytest.raises(SystemExit, match="no results yet"):
        scoreboard.main()
    for stamp in ("20260101-000000", "20260102-000000"):
        folder = tmp_path / stamp
        folder.mkdir()
        results = {
            "started": stamp,
            "provider": "fake",
            "model": "fake",
            "fake": True,
            "scenarios": [],
        }
        (folder / "results.json").write_text(json.dumps(results))
    scoreboard.main()
    assert "20260102-000000" in capsys.readouterr().out


def test_google_calls_send_the_login_and_the_billing_project(monkeypatch):
    class Credentials:
        token = "short-lived-token"

        def refresh(self, request):
            pass

    monkeypatch.setattr(google_api.google.auth, "default", lambda scopes: (Credentials(), "p"))
    seen = []

    def answer(request):
        seen.append(request)
        return httpx2.Response(200, json={"revisions": []})

    transport = httpx2.MockTransport(answer)
    url = "https://run.googleapis.com/v2/x"
    assert asyncio.run(google_api.get_json(url, "my-project", transport)) == {"revisions": []}
    assert seen[0].method == "GET"
    assert seen[0].headers["authorization"] == "Bearer short-lived-token"
    assert seen[0].headers["x-goog-user-project"] == "my-project"


def test_google_rest_errors_are_raised(monkeypatch):
    monkeypatch.setattr(google_api, "auth_headers", lambda project: {})
    denied = httpx2.MockTransport(lambda request: httpx2.Response(403))
    with pytest.raises(httpx2.HTTPStatusError):
        asyncio.run(google_api.get_json(f"https://x.invalid/{datetime.now(UTC):%Y}", "p", denied))
