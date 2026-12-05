"""Transcripts: what is saved, and that saving it changes nothing. No real model is called."""

import asyncio
import json
import re
import sys

import pytest

from evals import runner
from nightwatch.agents import single_agent
from nightwatch.agents.single_agent import Limits, instruction, investigate
from nightwatch.agents.transcript import Transcript, read
from tests.scripted_llm import ScriptedLlm, submit
from tests.test_agent import ALERT, READ_FOREVER, log_line, write_data
from tests.test_evals import RefusingLlm, scenario
from tests.test_format_retries import GROQ_400, GROQ_MESSAGE, good_call, groq  # noqa: F401


@pytest.fixture
def telemetry(tmp_path):
    return write_data(tmp_path, [log_line(30, "database query timed out", timeout_ms=50)])


def run(telemetry, model, path=None, **limits):
    transcript = Transcript(path) if path else None
    return asyncio.run(investigate(ALERT, telemetry, model, Limits(**limits), transcript))


def kinds(entries):
    return [entry["kind"] for entry in entries]


STEPS = [
    ("get_logs", {"service": "transactions"}),
    ("get_deploys", {"service": "transactions"}),
    submit(evidence_ids=["L99"]),  # rejected, so there is also an error to record
    submit(evidence_ids=["L1"]),
]


def test_everything_said_in_both_directions_is_saved(tmp_path, telemetry):
    path = tmp_path / "t.jsonl"
    result = run(telemetry, ScriptedLlm(steps=STEPS), path)
    entries = read(path)

    assert kinds(entries) == ["start", "instructions"] + ["model", "tool_result"] * 4 + ["end"]
    start, instructions = entries[:2]
    assert start["model"] == "scripted" and "Alert on transactions" in start["message"]
    assert instructions["system_instruction"].startswith(instruction()[:40])
    declared = instructions["tools"][0]["function_declarations"]
    assert "submit_report" in {tool["name"] for tool in declared}

    calls = [e["parts"][0]["function_call"] for e in entries if e["kind"] == "model"]
    assert [c["name"] for c in calls] == [step[0] for step in STEPS]
    assert calls[0]["args"] == {"service": "transactions"}
    assert entries[2]["usage"]["prompt_token_count"] == 10

    replies = [
        e["parts"][0]["function_response"]["response"]
        for e in entries
        if e["kind"] == "tool_result"
    ]
    assert replies[0]["results"][0]["message"] == "database query timed out"
    assert "changed_from_previous" in replies[1]["results"][0]
    assert "you were never shown ['L99']" in replies[2]["error"]
    assert replies[3] == {"status": "report received"}

    end = entries[-1]["result"]
    assert (end["status"], end["rejected_reports"]) == ("ok", 1)
    assert end["report"] == result.report.model_dump(mode="json")
    assert end["evidence"] == result.evidence


def test_saving_changes_nothing(tmp_path, telemetry):
    plain, recorded = ScriptedLlm(steps=STEPS), ScriptedLlm(steps=STEPS)
    without = run(telemetry, plain)
    with_one = run(telemetry, recorded, tmp_path / "t.jsonl")

    def sent(model):  # ADK gives every call a random id
        return [re.sub(r"adk-[0-9a-f-]+", "adk-id", request) for request in model.requests]

    assert sent(plain) == sent(recorded)
    timing = {"seconds", "wait_seconds"}
    assert without.model_dump(exclude=timing) == with_one.model_dump(exclude=timing)


def test_hitting_a_limit_is_recorded(tmp_path, telemetry):
    path = tmp_path / "t.jsonl"
    run(telemetry, ScriptedLlm(steps=READ_FOREVER), path, llm_calls=2)
    entries = read(path)
    assert kinds(entries)[-3:] == ["limit", "model", "end"]
    assert entries[-3]["llm_calls"] == 2
    assert entries[-1]["result"]["status"] == "limit_reached"


def test_a_time_limit_keeps_what_happened(tmp_path, telemetry):
    path = tmp_path / "t.jsonl"
    run(telemetry, ScriptedLlm(steps=READ_FOREVER, delay=0.2), path, seconds=0.5)
    entries = read(path)
    assert "tool_result" in kinds(entries)
    assert entries[-1]["result"]["status"] == "time_limit"


def test_a_crash_is_recorded_and_still_raised(tmp_path, telemetry):
    path = tmp_path / "t.jsonl"
    with pytest.raises(PermissionError):
        run(telemetry, RefusingLlm(), path)
    entries = read(path)
    assert kinds(entries) == ["start", "instructions", "model_error", "adk_error", "crashed"]
    assert entries[-1]["error"] == "PermissionError: 403 from the provider"
    assert entries[-1]["llm_calls"] == 1


def test_a_refused_call_keeps_the_providers_full_message_and_no_key(tmp_path, telemetry, groq):  # noqa: F811
    build, _ = groq
    path = tmp_path / "t.jsonl"
    run(telemetry, build((400, GROQ_400), good_call()), path)
    entries = read(path)
    (error,) = [e for e in entries if e["kind"] == "model_error"]
    assert GROQ_MESSAGE in error["error"]
    stand_in = next(e for e in entries if e["kind"] == "model")
    assert stand_in["parts"][0]["function_call"]["id"] == "refused-1"
    assert "not-a-real-key" not in path.read_text()


def test_an_earlier_record_is_never_written_over(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text("kept\n")
    with pytest.raises(FileExistsError):
        Transcript(path)
    assert path.read_text() == "kept\n"


def test_the_eval_runner_saves_one_per_scenario_and_a_rerun_keeps_it(tmp_path):
    scenarios = [scenario("tx-bad-currency")]
    first = tmp_path / "first"
    asyncio.run(runner.run_evals(scenarios, ScriptedLlm(steps=[submit()]), "fake", first))
    saved = first / "tx-bad-currency.transcript.jsonl"
    assert read(saved)[-1]["kind"] == "end"

    second = tmp_path / "second"
    model = ScriptedLlm(steps=["not called"])
    asyncio.run(runner.run_evals([], model, "fake", second, old_folder=first))
    assert (second / saved.name).read_text() == saved.read_text()


def test_the_command_line_saves_one_too(tmp_path, monkeypatch, capsys):
    write_data(tmp_path, [log_line(1, "fine")])
    path = tmp_path / "out" / "t.jsonl"
    command = ["x", "--service", "transactions", "--summary", "Requests are failing."]
    command += ["--data-dir", str(tmp_path), "--transcript", str(path)]
    monkeypatch.setattr(sys, "argv", command)
    asyncio.run(single_agent.main())
    assert json.loads(path.read_text().splitlines()[-1])["kind"] == "end"
    assert f"Transcript: {path}" in capsys.readouterr().out


def test_why_a_reply_ended_is_saved(tmp_path, telemetry):
    path = tmp_path / "t.jsonl"
    run(telemetry, ScriptedLlm(steps=["I am done"], finish_reason="MAX_TOKENS"), path)
    (reply,) = [e for e in read(path) if e["kind"] == "model"]
    assert reply["finish_reason"] == "MAX_TOKENS"
