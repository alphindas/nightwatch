"""Tool calls with the wrong shape. The Groq tests run the real LiteLLM and ADK code against
a fake Groq server on this machine. Nothing leaves the machine and no model is called."""

import asyncio
import inspect
import json
import re
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from evals import runner, scoreboard
from nightwatch.agents.format_errors import REPORT_EXAMPLE, provider_refusal, report_shape_problem
from nightwatch.agents.llm import LlmSettings, make_model
from nightwatch.agents.report import Alert, Guess, ReportArguments, RuledOut, SettingChange
from nightwatch.agents.single_agent import instruction, investigate
from nightwatch.agents.tools import Toolbox
from nightwatch.common.categories import CATEGORIES
from nightwatch.common.telemetry import LocalTelemetry
from tests.scripted_llm import ScriptedLlm, submit
from tests.test_evals import scenario

# The exact message of the failed run saved in evals/results/20261204-095608.
GROQ_MESSAGE = (
    "Tool call validation failed: tool call validation failed: parameters for tool "
    "submit_report did not match schema: errors: [`/guesses/0`: missing properties: "
    "'service', 'category', 'explanation']"
)
GROQ_400 = {
    "error": {"message": GROQ_MESSAGE, "type": "invalid_request_error", "code": "tool_use_failed"}
}
GOOD_GUESS = {"service": "transactions", "category": "unknown", "explanation": "-", "confidence": 0}
# What gpt-oss sent: "cause" instead of "category", no "service" or "explanation".
WRONG_GUESS = {"cause": "invalid_setting_value", "confidence": 0.9}
GOOD_REPORT = {"guesses": [GOOD_GUESS], "evidence_ids": [], "fix_action": "escalate"}


def good_call():
    call = {"name": "submit_report", "arguments": json.dumps(GOOD_REPORT)}
    message = {
        "role": "assistant",
        "tool_calls": [{"id": "c1", "type": "function", "function": call}],
    }
    return 200, {
        "id": "x",
        "object": "chat.completion",
        "created": 0,
        "model": "openai/gpt-oss-120b",
        "service_tier": "on_demand",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
    }


@pytest.fixture
def groq(monkeypatch):
    """A Groq model whose requests go to a local server that gives the listed replies, the
    last one for ever. Returns a function that builds it, and the requests it received."""
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    received, servers = [], []

    def build(*replies):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
                status, body = replies[min(len(received), len(replies)) - 1]
                out = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(out)))
                self.send_header("retry-after", "0")
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        model = make_model(LlmSettings("groq", "openai/gpt-oss-120b", api_key="not-a-real-key"))
        model._additional_args["api_base"] = f"http://127.0.0.1:{server.server_port}/openai/v1"
        return model

    yield build, received
    for server in servers:
        server.shutdown()
        server.server_close()


def run_agent(tmp_path, model):
    alert_time = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    alert = Alert(service="transactions", summary="Requests are failing.", time=alert_time)
    return asyncio.run(investigate(alert, LocalTelemetry(tmp_path), model))


# ---------- the Groq error ----------


def test_the_groq_error_goes_back_to_the_model_which_tries_again(tmp_path, groq):
    build, received = groq
    result = run_agent(tmp_path, build((400, GROQ_400), good_call()))

    assert (result.status, result.format_retries, result.llm_calls) == ("ok", 1, 2)
    assert result.report.fix.action == "escalate"
    assert len(received) == 2  # LiteLLM did not resend the refused request by itself
    tools = {t["function"]["name"]: t["function"]["parameters"] for t in received[0]["tools"]}
    guess = tools["submit_report"]["$defs"]["Guess"]  # what Groq checks the arguments against
    assert guess["additionalProperties"] is False
    assert guess["required"] == ["service", "category", "explanation", "confidence"]
    assert guess["properties"]["category"]["enum"] == list(CATEGORIES)
    call, answer = received[1]["messages"][-2:]
    assert call["tool_calls"][0]["function"]["name"] == "submit_report"
    assert answer["role"] == "tool" and answer["tool_call_id"] == call["tool_calls"][0]["id"]
    assert "missing properties: 'service', 'category', 'explanation'" in answer["content"]
    assert "category" in answer["content"] and "evidence_ids" in answer["content"]


def test_refused_every_time_is_bad_report_format_within_the_cap(tmp_path, groq):
    build, received = groq
    result = run_agent(tmp_path, build((400, GROQ_400)))

    assert result.status == "bad_report_format"
    assert (result.llm_calls, result.format_retries, len(received)) == (10, 10, 10)
    assert result.report is None


def test_other_bad_requests_still_fail_loudly_and_once(tmp_path, groq):
    build, received = groq
    other = {"error": {"message": "model not found", "type": "invalid_request_error"}}
    with pytest.raises(Exception, match="model not found"):
        run_agent(tmp_path, build((400, other)))
    assert len(received) == 1


def test_rate_limits_are_still_retried(tmp_path, groq):
    build, received = groq
    slow_down = {"error": {"message": "Rate limit reached", "code": "rate_limit_exceeded"}}
    result = run_agent(tmp_path, build((429, slow_down), good_call()))
    assert result.status == "ok"
    assert (len(received), result.format_retries) == (2, 0)


def test_reading_the_provider_message():
    error = Exception(f"litellm.BadRequestError: GroqException - {json.dumps(GROQ_400)} Retried")
    assert provider_refusal(error) == ("submit_report", GROQ_MESSAGE)
    assert provider_refusal(Exception("403 from the provider")) is None
    unnamed = Exception(
        '{"error": {"message": "Failed to call a function", "code": "tool_use_failed"}}'
    )
    assert provider_refusal(unnamed) == ("", "Failed to call a function")


# ---------- providers that let a wrong shape through ----------


@pytest.mark.parametrize(
    "changes, said",
    [
        ({"guesses": [WRONG_GUESS]}, "guesses.0.cause: Extra inputs are not permitted"),
        ({"guesses": [{**GOOD_GUESS, "cause": "x"}]}, "guesses.0.cause"),
        ({"root_cause": "x"}, "root_cause: Extra inputs are not permitted"),
        ({"guesses": [{**GOOD_GUESS, "confidence": "very"}]}, "guesses.0.confidence"),
    ],
)
def test_wrong_field_names_are_never_silently_accepted(tmp_path, changes, said):
    model = ScriptedLlm(steps=[submit(**changes), submit()])
    result = run_agent(tmp_path, model)
    assert (result.status, result.format_retries, result.rejected_reports) == ("ok", 1, 0)
    assert said in model.requests[-1]


def test_a_fixed_shape_with_bad_content_is_not_called_a_format_problem(tmp_path):
    not_allowed = submit(fix_action="delete")
    model = ScriptedLlm(steps=[submit(guesses=[WRONG_GUESS]), not_allowed, "I give up"])
    result = run_agent(tmp_path, model)
    assert (result.status, result.format_retries, result.rejected_reports) == ("no_report", 1, 1)


def test_a_scenario_with_a_bad_report_is_scored_not_crashed(tmp_path):
    model = ScriptedLlm(steps=[submit(guesses=[WRONG_GUESS])])
    row = asyncio.run(runner.evaluate(scenario("tx-bad-currency"), tmp_path, model))

    assert row["valid"] is True and row["problems"] == []
    assert (row["status"], row["format_retries"]) == ("bad_report_format", 10)
    assert (row["top1"], row["top3"], row["unsafe_fix"]) == (False, False, False)
    results = {
        "started": "now",
        "provider": "x",
        "model": "x",
        "fake": False,
        "scenarios": [row, {**row, "format_retries": 2, "status": "ok"}],
    }
    table = scoreboard.render(results)
    assert "| Format retries | 12 |" in table
    assert "| 10 | no | no | no | bad_report_format |" in table
    old = {k: v for k, v in row.items() if k != "format_retries"}
    assert "| Format retries | n/a |" in scoreboard.render({**results, "scenarios": [old]})


# ---------- the schema and the instructions agree ----------


def test_the_example_and_the_schema_use_the_same_names():
    assert REPORT_EXAMPLE in instruction()
    guess_names = set(Guess.model_fields)
    names = set(re.findall(r'"(\w+)":', REPORT_EXAMPLE))
    top = {"guesses", "evidence_ids", "fix_action", "fix_reason", "setting_changes", "ruled_out"}
    assert names == guess_names | top | set(SettingChange.model_fields) | set(RuledOut.model_fields)
    parameters = set(inspect.signature(Toolbox.submit_report).parameters)
    assert set(ReportArguments.model_fields) == parameters - {"self", "tool_context"}


def test_the_model_is_shown_the_allowed_values_and_no_extra_fields():
    schema = Guess.model_json_schema()
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["service", "category", "explanation", "confidence"]
    assert schema["properties"]["category"]["enum"] == list(CATEGORIES)
    assert schema["properties"]["service"]["enum"] == ["transactions", "supportloop"]
    assert report_shape_problem(GOOD_REPORT) == ""
