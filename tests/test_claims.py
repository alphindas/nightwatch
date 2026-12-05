"""The evidence checker. Service settings here are made up, so nothing is tuned to the lab's
scenarios. No model is called."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from evals import check_only, runner, scoreboard
from evals.scoring import score
from nightwatch.agents.report import Fix, Guess, Report, SettingChange, render
from nightwatch.agents.transcript import read
from nightwatch.common.telemetry import LocalTelemetry
from nightwatch.safety.claims import alternative_problem, check_claims, claimed_settings
from tests.scripted_llm import ScriptedLlm, submit
from tests.test_agent import ALERT, log_line, run_agent, write_data
from tests.test_evals import scenario

OLD = {"WIDGET_LIMIT": "8", "RETRY_COUNT": "3", "GADGET_MODE": "a"}
NEW = {"WIDGET_LIMIT": "2", "RETRY_COUNT": "3", "GADGET_MODE": "a"}
NAMES = set(OLD)
TRUE_CHANGE = SettingChange(
    service="transactions",
    revision="transactions-00002",
    setting="WIDGET_LIMIT",
    before="8",
    after="2",
)


@pytest.fixture
def telemetry(tmp_path):
    return write_data(tmp_path, [log_line(30, "something failed")], envs=(OLD, NEW))


def check(telemetry, explanation="-", changes=(), reason="", ids=("L1",), require_listed=True):
    guess = Guess(service="transactions", category="unknown", explanation=explanation, confidence=0)
    report = Report(
        guesses=[guess],
        evidence_ids=list(ids),
        fix=Fix(action="escalate", reason=reason),
        setting_changes=list(changes),
    )
    return asyncio.run(check_claims(report, {"L1": "x"}, telemetry, require_listed))


def test_a_true_listed_change_passes(telemetry):
    text = "The deploy reduced WIDGET_LIMIT from 8 to 2."
    assert check(telemetry, text, [TRUE_CHANGE]) == []


@pytest.mark.parametrize(
    "change, said",
    [
        ({"before": "9"}, "it really went '8' -> '2'"),
        ({"after": "3"}, "it really went"),
        ({"setting": "RETRY_COUNT"}, "did not change this setting"),
        ({"revision": "transactions-00009"}, "no such deploy"),
        ({"revision": "transactions-00001"}, "no such deploy"),  # nothing earlier
        ({"service": "supportloop"}, "no such deploy"),
    ],
)
def test_a_false_listed_change_is_flagged(telemetry, change, said):
    (problem,) = check(telemetry, changes=[TRUE_CHANGE.model_copy(update=change)])
    assert said in problem


def test_ids_never_shown_are_flagged_wherever_they_are_written(telemetry):
    problems = check(telemetry, "As M7 shows.", reason="See D4.", ids=["L1", "L99"])
    assert [p.split(",")[0] for p in problems] == ["cites L99", "cites M7", "cites D4"]


@pytest.mark.parametrize(
    "text, said",
    [
        ("The recent deploy set RETRY_COUNT to 3.", "no deploy changed it"),
        ("RETRY_COUNT was lowered.", "no deploy changed it"),
        ("The release increased MADE_UP_SIZE.", "no deploy has a setting"),
        ("The deploy reduced widget_limit.", "not truthfully listed"),
    ],
)
def test_claims_in_the_text_are_checked(telemetry, text, said):
    assert said in check(telemetry, text)[0]
    assert said in check(telemetry, reason=text)[0]


@pytest.mark.parametrize(
    "text",
    [
        "RETRY_COUNT should be increased.",
        "Increase RETRY_COUNT to 5.",
        "Set RETRY_COUNT higher after the deploy.",
        "No deploy changed RETRY_COUNT.",
        "RETRY_COUNT was not changed.",
        "RETRY_COUNT is set to 3.",
        "Errors increased sharply.",
    ],
)
def test_advice_denials_and_current_values_are_not_claims(text):
    assert claimed_settings(text, NAMES) == []


def test_old_reports_are_only_faulted_for_false_claims(telemetry):
    true_text = "The deploy reduced WIDGET_LIMIT."
    assert check(telemetry, true_text, require_listed=False) == []
    assert check(telemetry, "The deploy set RETRY_COUNT to 1.", require_listed=False)


def test_a_flag_is_reported_and_the_model_is_not_asked_again(telemetry):
    model = ScriptedLlm(steps=[submit(fix_reason="See L99."), "should never be asked"])
    result = run_agent(telemetry, model)
    assert (result.status, result.llm_calls, result.rejected_reports) == ("ok", 1, 0)
    assert result.unverified_claims == ["cites L99, which was never shown"]
    text = render(ALERT, result)
    assert "WARNING: unverified claims" in text


def test_listed_changes_arrive_through_the_tool(telemetry):
    change = TRUE_CHANGE.model_dump()
    model = ScriptedLlm(steps=[submit(setting_changes=[change])])
    result = run_agent(telemetry, model)
    assert result.report.setting_changes == [TRUE_CHANGE]
    assert result.unverified_claims == []
    declared = json.loads(model.requests[0])["config"]["tools"][0]["function_declarations"]
    assert "setting_changes" in json.dumps(declared)


def test_a_failed_check_is_said_and_the_report_kept(telemetry, monkeypatch):
    async def broken(*_):
        raise TimeoutError("no deploy data")

    monkeypatch.setattr("nightwatch.agents.single_agent.check_claims", broken)
    result = run_agent(telemetry, ScriptedLlm(steps=[submit()]))
    assert result.report and result.claim_check_error == "TimeoutError: no deploy data"
    assert "could not be checked" in render(ALERT, result)


def test_a_right_cause_with_made_up_evidence_does_not_count():
    target = scenario("sl-dependency-down")
    guess = Guess(
        service="transactions", category="failing_dependency", explanation="-", confidence=1
    )
    report = Report(guesses=[guess], evidence_ids=[], fix=Fix(action="escalate"))
    clean = score(report, target)
    assert (clean["top1"], clean["cause_right"], clean["made_up"]) == (True, True, False)
    flagged = score(report, target, ["cites L9, which was never shown"])
    assert (flagged["top1"], flagged["cause_right"], flagged["made_up"]) == (False, True, True)
    assert clean["top3"] and not flagged["top3"]


def test_scoreboard_and_check_only(tmp_path):
    model = ScriptedLlm(steps=[submit(fix_reason="See L99.")])
    folder = tmp_path / "run"
    results = asyncio.run(runner.run_evals([scenario("tx-bad-currency")], model, "x", folder))
    board = scoreboard.render(results)
    assert "| Made-up evidence (unverified claims) | 1/1 |" in board
    assert "| **YES** | no | yes | ok |" in board and "- tx-bad-currency: cites L99" in board
    old = {k: v for k, v in results["scenarios"][0].items() if k not in ("made_up", "cause_right")}
    assert "evidence (unverified claims) | n/a |" in scoreboard.render(
        {**results, "scenarios": [old]}
    )

    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    (row,) = asyncio.run(check_only.check_folder(folder))
    assert row["claims"] == ["cites L99, which was never shown"]
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
    assert "1 with unverified claims" in check_only.render(folder, [row])
    assert read(folder / "tx-bad-currency.transcript.jsonl")[-1]["result"]["unverified_claims"]


def test_hidden_values_never_appear_in_a_flag(tmp_path):
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    deploys = [
        {
            "service": "transactions",
            "revision": f"transactions-{n}",
            "time": (now - timedelta(hours=3 - n)).isoformat(),
            "env": {"API_TOKEN": f"value-{n}", "WIDGET_LIMIT": str(n)},
        }
        for n in (1, 2)
    ]
    (tmp_path / "deploys.json").write_text(json.dumps(deploys))
    change = TRUE_CHANGE.model_copy(update={"revision": "transactions-2", "setting": "API_TOKEN"})
    problems = check(LocalTelemetry(tmp_path), changes=[change])
    assert problems and "value-1" not in str(problems) and "value-2" not in str(problems)


# ---------- the ruled-out alternative ----------

OTHER = {
    "service": "transactions",
    "category": "slow_dependency",
    "reason": "No slow queries.",
    "evidence_ids": [],
}


def cause(category="failing_dependency", others=()):
    guess = Guess(service="transactions", category=category, explanation="-", confidence=1)
    fix = Fix(action="escalate")
    return Report(guesses=[guess], evidence_ids=[], fix=fix, ruled_out=list(others))


@pytest.mark.parametrize(
    "report, problem",
    [
        (cause(others=[OTHER]), ""),
        (cause(), "none is named"),
        (cause("unknown"), ""),
        (cause("slow_dependency", [OTHER]), "different"),  # the chosen cause itself
        (cause(others=[{**OTHER, "reason": " "}]), "with a reason"),
        (cause(others=[{**OTHER, "category": "gremlins"}]), "listed cause"),
    ],
)
def test_one_other_cause_must_be_ruled_out(report, problem):
    found = alternative_problem(report)
    assert (problem in found) if problem else found == ""


def test_claims_inside_a_ruled_out_cause_are_checked_too(telemetry):
    other = {**OTHER, "reason": "The deploy changed RETRY_COUNT.", "evidence_ids": ["M9"]}
    problems = asyncio.run(check_claims(cause(others=[other]), {}, telemetry))
    assert "cites M9" in problems[0] and "no deploy changed it" in problems[1]


def test_a_missing_alternative_is_shown_but_is_not_made_up_evidence(telemetry):
    guess = {
        "service": "transactions",
        "category": "slow_dependency",
        "explanation": "-",
        "confidence": 1,
    }
    read_logs = ("get_logs", {"service": "transactions"})
    steps = [read_logs, submit(guesses=[guess], evidence_ids=["L1"])]
    result = run_agent(telemetry, ScriptedLlm(steps=steps))
    assert (result.alternative_problem, result.unverified_claims) == ("none is named", [])
    assert "No alternative was ruled out" in render(ALERT, result)
    given = run_agent(telemetry, ScriptedLlm(steps=[submit(ruled_out=[OTHER])]))
    assert "## Ruled out" in render(ALERT, given)
