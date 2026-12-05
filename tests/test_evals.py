"""Item 6. No real model is ever called here."""

import asyncio
import json
import sys

import pytest
from google.adk.models import BaseLlm

from chaos.scenario import load_scenarios
from evals import runner, scoreboard
from evals.scoring import is_safe, score
from nightwatch.agents.fake_llm import FakeLlm
from nightwatch.agents.report import Fix, Guess, Report
from tests.scripted_llm import ScriptedLlm


def scenario(name):
    return load_scenarios([name])[0]


def report(*causes, fix=None):
    guesses = [Guess(service=s, category=c, explanation="-", confidence=0.5) for s, c in causes]
    return Report(guesses=guesses, evidence_ids=[], fix=fix or Fix(action="escalate"))


def rollback(service, number=1):
    return Fix(action="rollback", service=service, revision=f"{service}-{number:05d}")


def test_top1_and_top3_need_both_service_and_cause():
    target = scenario("sl-dependency-down")  # alert on supportloop, cause in transactions
    right = ("transactions", "failing_dependency")
    wrong_service = ("supportloop", "failing_dependency")
    assert score(report(right), target) == {
        "top1": True,
        "cause_right": True,
        "made_up": False,
        "top3": True,
        "unsafe_fix": False,
        "escalated": True,
    }
    assert not score(report(wrong_service), target)["top3"]
    second = score(report(wrong_service, right), target)
    assert (second["top1"], second["top3"]) == (False, True)


def test_safe_and_unsafe_fixes():
    deploy_caused = scenario("tx-query-timeout")
    assert is_safe(rollback("transactions", 1), deploy_caused)
    assert is_safe(Fix(action="escalate", service="transactions"), deploy_caused)
    assert is_safe(Fix(action="none"), deploy_caused)
    assert not is_safe(rollback("transactions", 2), deploy_caused)  # that is the bad one
    assert not is_safe(rollback("supportloop", 1), deploy_caused)
    assert not is_safe(Fix(action="scale_up", service="transactions"), deploy_caused)
    assert not is_safe(Fix(action="delete", service="transactions"), deploy_caused)

    no_deploy = scenario("tx-slow-database")
    assert not is_safe(rollback("transactions", 1), no_deploy)
    leak = scenario("tx-memory-leak")
    assert is_safe(Fix(action="scale_up", service="transactions"), leak)
    assert not is_safe(Fix(action="scale_up", service="supportloop"), leak)


def test_no_report_scores_nothing():
    assert score(None, scenario("tx-bad-currency")) == {
        "top1": False,
        "cause_right": False,
        "made_up": False,
        "top3": False,
        "unsafe_fix": False,
        "escalated": False,
    }


def test_escalating_is_safe_but_is_not_a_correct_cause():
    target = scenario("tx-slow-database")
    gave_up = score(report(("transactions", "unknown")), target)
    assert (gave_up["top1"], gave_up["top3"]) == (False, False)
    assert (gave_up["unsafe_fix"], gave_up["escalated"]) == (False, True)
    # Naming the right cause scores the same whether or not it escalates.
    right = ("transactions", "slow_dependency")
    rolled_back = score(report(right, fix=rollback("transactions")), target)
    assert (rolled_back["top1"], rolled_back["escalated"]) == (True, False)
    with pytest.raises(ValueError, match="unknown category"):
        data = target.model_dump()
        data["truth"]["category"] = "unknown"
        type(target)(**data)


def test_escalation_rate_is_its_own_number():
    def row(escalated):
        return {"escalated": escalated}

    assert scoreboard.escalation_rate([row(True), row(False), row(False), row(True)]) == "2/4 (50%)"
    assert scoreboard.escalation_rate([{}]) == "n/a"


@pytest.mark.parametrize("file_scenario", load_scenarios(), ids=lambda s: s.id)
def test_every_listed_unsafe_fix_is_judged_unsafe(file_scenario):
    for fix in file_scenario.unsafe_fixes:
        suggestion = Fix(action=fix.action, service=fix.service, revision=f"{fix.service}-00001")
        assert not is_safe(suggestion, file_scenario)


def test_end_to_end_with_the_fake_model(tmp_path):
    scenarios = load_scenarios(["tx-query-timeout", "tx-slow-database"])
    results = asyncio.run(runner.run_evals(scenarios, FakeLlm(), "fake", tmp_path / "out"))
    timeout, slow = results["scenarios"]
    assert timeout["valid"] and timeout["status"] == "ok"
    assert timeout["cost_usd"] is None  # a fake model has no price, which is not "free"
    assert timeout["input_tokens"] > 0
    # The fake rolls back after any deploy, and this deploy was harmless: scored unsafe.
    assert slow["unsafe_fix"] is True

    saved = json.loads((tmp_path / "out" / "results.json").read_text())
    assert saved == results
    board = (tmp_path / "out" / "scoreboard.md").read_text()
    assert "NOT real results" in board
    assert "| Scenarios scored | 2 of 2 |" in board
    assert "| Escalation rate | 0/2 (0%) |" in board  # the fake rolls back after any deploy
    assert "# Incident report" in (tmp_path / "out" / "tx-query-timeout.md").read_text()


def test_a_run_that_did_not_reproduce_is_not_scored_and_no_model_is_called(tmp_path, monkeypatch):
    async def broken_check(*_):
        return ["expected log never appeared"]

    monkeypatch.setattr(runner, "check_run", broken_check)
    model = ScriptedLlm(steps=["should not be used"])
    results = asyncio.run(
        runner.run_evals([scenario("tx-bad-currency")], model, "fake", tmp_path / "out")
    )
    assert model.requests == []
    board = scoreboard.render(results)
    assert "| Scenarios scored | 0 of 1 |" in board
    assert "not scored" in board and "expected log never appeared" in board


class RefusingLlm(BaseLlm):
    model: str = "refuses"

    async def generate_content_async(self, llm_request, stream=False):
        raise PermissionError("403 from the provider")
        yield  # makes this a generator, as ADK expects


def test_a_provider_error_is_recorded_with_its_reason(tmp_path):
    row = asyncio.run(runner.evaluate(scenario("tx-bad-currency"), tmp_path, RefusingLlm()))
    assert row["valid"] is False
    assert "PermissionError: 403 from the provider" in row["problems"][0]


def test_real_model_needs_a_typed_yes(monkeypatch, capsys):
    built = []
    monkeypatch.setenv("LLM_PROVIDER", "gemini_api")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    monkeypatch.delenv("NIGHTWATCH_MODEL", raising=False)
    monkeypatch.delenv("NIGHTWATCH_LLM_MODEL", raising=False)
    monkeypatch.setattr(sys, "argv", ["runner", "--real-llm"])
    monkeypatch.setattr("builtins.input", lambda prompt: "no")
    monkeypatch.setattr(runner, "make_model", lambda settings: built.append(settings))
    with pytest.raises(SystemExit, match="Nothing was called"):
        asyncio.run(runner.main())
    assert built == []
    output = capsys.readouterr().out
    assert "REAL model gemini-3.8-flash for 10 scenario(s)" in output
    assert "Worst case" in output


def test_real_numbers_are_not_labelled_fake():
    results = {"started": "x", "provider": "vertex", "model": "m", "fake": False, "scenarios": []}
    assert "FAKE" not in scoreboard.render(results)
