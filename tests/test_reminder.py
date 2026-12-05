"""One reminder after a written answer. No model is called."""

import asyncio

import pytest

from evals import runner, scoreboard
from nightwatch.agents.single_agent import REMINDER, Limits, investigate
from nightwatch.agents.transcript import Transcript, read
from tests.scripted_llm import ScriptedLlm, submit
from tests.test_agent import ALERT, log_line, run_agent, write_data
from tests.test_evals import scenario

READ = ("get_logs", {"service": "transactions"})


@pytest.fixture
def telemetry(tmp_path):
    return write_data(tmp_path, [log_line(30, "database query timed out")])


def test_a_written_answer_gets_one_reminder_and_can_then_submit(tmp_path, telemetry):
    model = ScriptedLlm(steps=[READ, '{"guesses": []}', submit()])
    path = tmp_path / "t.jsonl"
    result = asyncio.run(
        investigate(ALERT, telemetry, model, Limits(), transcript=Transcript(path))
    )
    assert (result.status, result.reminded, result.llm_calls) == ("ok", True, 3)
    assert REMINDER not in model.requests[1] and REMINDER in model.requests[2]
    assert "database query timed out" in model.requests[2]  # same conversation
    assert [e["kind"] for e in read(path)].count("reminder") == 1


def test_there_is_only_one_reminder(telemetry):
    model = ScriptedLlm(steps=["my answer"])
    result = run_agent(telemetry, model)
    assert (result.status, result.reminded, result.llm_calls) == ("no_report", True, 2)
    assert result.report is None  # text is never accepted as a report


def test_no_reminder_past_the_cap_on_model_calls(telemetry):
    result = run_agent(telemetry, ScriptedLlm(steps=[READ, "answer"]), llm_calls=2)
    assert (result.status, result.reminded, result.llm_calls) == ("no_report", False, 2)


def test_no_reminder_when_the_report_was_submitted_or_the_run_was_stopped(telemetry):
    assert not run_agent(telemetry, ScriptedLlm(steps=[submit()])).reminded
    stopped = run_agent(telemetry, ScriptedLlm(steps=[READ]), llm_calls=2)
    assert (stopped.status, stopped.reminded) == ("limit_reached", False)


def test_the_scoreboard_counts_reminders(tmp_path):
    model = ScriptedLlm(steps=["answer", submit()])
    row = asyncio.run(runner.evaluate(scenario("tx-bad-currency"), tmp_path, model))
    assert row["reminded"] is True
    results = {"started": "x", "provider": "x", "model": "x", "fake": False, "scenarios": [row]}
    board = scoreboard.render(results)
    assert "| Reminded to submit | 1/1 |" in board and "| yes | yes | ok |" in board
