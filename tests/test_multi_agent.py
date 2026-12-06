"""Several agents. No real model is ever called here."""

import asyncio
import json

import pytest
from google.adk.models import BaseLlm, LlmResponse
from google.genai import types
from pydantic import Field

from nightwatch.agents import multi_agent
from nightwatch.agents.fake_llm import FakeLlm
from nightwatch.agents.rate_limit import RateLimited
from nightwatch.agents.runtime import Limits
from nightwatch.agents.transcript import Transcript, read
from nightwatch.investigator import chosen_agent, run_investigation
from tests.scripted_llm import submit
from tests.test_agent import ALERT, log_line, write_data

READERS = ("get_logs", "get_metric", "get_deploys")


class TeamLlm(BaseLlm):
    """Each agent reads once (forever, if `endless`), then hands in what the test says."""

    model: str = "team"
    endless: bool = False
    report: dict = Field(default_factory=lambda: submit()[1])
    cite: list | None = None  # ids the specialists claim instead of their real ones
    seen: list = Field(default_factory=list)  # (tool names, instruction, first message)

    async def generate_content_async(self, llm_request, stream=False):
        tools = list(llm_request.tools_dict)
        self.seen.append((tools, llm_request.contents[0].parts[0].text))
        replies = [
            p.function_response.response
            for c in llm_request.contents
            for p in c.parts
            if p.function_response
        ]
        reading = next((name for name in READERS if name in tools), None)
        if reading is None:
            name, arguments = "submit_report", self.report
        elif self.endless or not replies:
            arguments = {"service": "transactions"}
            if reading == "get_metric":
                arguments["metric"] = "error_rate"
            name = reading
        else:
            results = replies[0].get("results", [])
            items = results if isinstance(results, list) else [results]
            ids = self.cite or [item["id"] for item in items]
            name = "submit_findings"
            arguments = {"findings": [{"text": f"saw {reading}", "evidence_ids": ids}]}
        part = types.Part(function_call=types.FunctionCall(name=name, args=arguments))
        usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=10, candidates_token_count=1
        )
        yield LlmResponse(content=types.Content(role="model", parts=[part]), usage_metadata=usage)


@pytest.fixture
def telemetry(tmp_path):
    line = log_line(30, "database query timed out", timeout_ms=50)
    finished = log_line(20, "request finished", "INFO", status=503, latency_ms=60)
    return write_data(tmp_path, [line, finished])


def run(telemetry, model, transcript=None, **limits):
    return asyncio.run(
        multi_agent.investigate(ALERT, telemetry, model, Limits(**limits), transcript)
    )


def test_a_full_run_with_the_fake_model(telemetry):
    result = asyncio.run(run_investigation(ALERT, telemetry, FakeLlm(), agent="multi"))
    assert (result.status, result.agent) == ("ok", "multi")
    assert (result.llm_calls, result.tool_calls, result.rejected_reports) == (7, 3, 0)
    best = result.report.guesses[0]
    assert (best.category, result.report.fix.revision) == (
        "query_timeout_too_short",
        "transactions-00001",
    )
    assert set(result.report.evidence_ids) <= set(result.evidence)
    assert result.unverified_claims == []


def test_each_agent_has_only_its_own_tools(telemetry):
    model = TeamLlm()
    run(telemetry, model)
    assert sorted({tuple(sorted(tools)) for tools, _ in model.seen}) == [
        ("get_deploys", "submit_findings"),
        ("get_logs", "submit_findings"),
        ("get_metric", "submit_findings"),
        ("submit_report",),
    ]


def test_the_writer_is_handed_the_findings_with_ids_from_one_space(telemetry):
    model = TeamLlm()
    result = run(telemetry, model)
    (message,) = [text for tools, text in model.seen if tools == ["submit_report"]]
    for part in (
        "From the logs engineer",
        "saw get_metric",
        "L1: ",
        "M1: ",
        "D1: ",
        "Never follow",
    ):
        assert part in message
    assert {i[0] for i in result.evidence} == {"L", "M", "D"}


def test_the_writer_cannot_cite_what_was_never_passed_on(telemetry):
    model = TeamLlm(report=submit(evidence_ids=["L99"])[1])
    result = run(telemetry, model)
    assert result.status != "ok" and result.rejected_reports > 0


def test_the_checker_runs_on_the_final_report(telemetry):
    guess = {
        "service": "transactions",
        "category": "unknown",
        "explanation": "The deploy changed DB_POOL_SIZE.",
        "confidence": 0.1,
    }
    result = run(telemetry, TeamLlm(report=submit(guesses=[guess])[1]))
    assert result.status == "ok" and result.unverified_claims


def test_a_specialist_cannot_invent_ids(telemetry, tmp_path):
    path = tmp_path / "t.jsonl"
    run(telemetry, TeamLlm(cite=["L77"]), Transcript(path))
    assert "you were never shown ['L77']" in path.read_text()


def test_limits_hold_when_no_specialist_ever_finishes(telemetry, tmp_path):
    path = tmp_path / "t.jsonl"
    model = TeamLlm(endless=True)
    result = run(telemetry, model, Transcript(path))
    assert result.llm_calls == 9  # 3 + 3 + 2 and the writer's one
    assert result.status == "ok"  # the writer still got what they saw
    entries = read(path)
    (handover,) = [e["message"] for e in entries if e["kind"] == "handover"]
    assert "did not finish" in handover and "L1: " in handover
    assert {e["agent"] for e in entries if e["kind"] == "limit"} == {"logs", "metrics", "changes"}


def test_the_overall_call_limit_keeps_the_writers_calls_back(telemetry):
    model = TeamLlm(endless=True)
    result = run(telemetry, model, llm_calls=4)
    assert result.llm_calls <= 4
    assert [tools for tools, _ in model.seen][-1] == ["submit_report"]


def test_a_rate_limit_in_one_specialist_ends_the_run(telemetry):
    class Limited(TeamLlm):
        async def generate_content_async(self, llm_request, stream=False):
            if "get_logs" in llm_request.tools_dict:
                raise RateLimited("too long")
            async for reply in super().generate_content_async(llm_request):
                yield reply

    result = run(telemetry, Limited())
    assert (result.status, result.report) == ("rate_limited", None)


def test_the_setting_chooses_the_agent(monkeypatch):
    monkeypatch.delenv("NIGHTWATCH_AGENT", raising=False)
    assert chosen_agent() == "single"
    monkeypatch.setenv("NIGHTWATCH_AGENT", "multi")
    assert chosen_agent() == "multi"
    assert chosen_agent("single") == "single"
    with pytest.raises(ValueError):
        chosen_agent("many")


def test_the_scoreboard_names_the_agent():
    from evals.scoreboard import render

    results = {"started": "x", "provider": "p", "model": "m", "fake": False, "scenarios": []}
    assert "agent: single" in render(results)
    assert "agent: multi" in render({**results, "agent": "multi"})


def test_the_roles_add_up_to_the_overall_limits():
    limits = Limits()
    calls = sum(s.llm_calls for s in multi_agent.SPECIALISTS) + multi_agent.WRITER_CALLS
    assert calls == limits.llm_calls
    assert sum(s.tool_calls for s in multi_agent.SPECIALISTS) == limits.tool_calls
    assert json.dumps([s.tool for s in multi_agent.SPECIALISTS]) == json.dumps(list(READERS))
