"""LLM_PROVIDER=gemini_api from end to end, against a stand-in server on this machine.

The real Google library builds and reads every request. Nothing leaves the laptop."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from nightwatch.agents import rate_limit
from nightwatch.agents.llm import load_llm_settings, make_model
from nightwatch.investigator import run_investigation
from tests.scripted_llm import submit
from tests.test_agent import ALERT, log_line, write_data


def reply_to(body: dict) -> dict:
    names = [f["name"] for tool in body["tools"] for f in tool["functionDeclarations"]]
    if "submit_report" in names:
        name, arguments = submit()
    else:
        name, arguments = "submit_findings", {"findings": []}
    part = {"functionCall": {"name": name, "args": arguments}}
    return {
        "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
    }


@pytest.fixture
def gemini(monkeypatch):
    seen = {"paths": [], "status": 200, "first": []}  # "first": statuses to give before "status"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["paths"].append(self.path)
            status = seen["first"].pop(0) if seen["first"] else seen["status"]
            if status == 200:
                reply = reply_to(body)
            else:
                reply = {"error": {"code": status, "message": "quota"}}
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LLM_PROVIDER", "gemini_api")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    monkeypatch.delenv("NIGHTWATCH_LLM_MODEL", raising=False)
    monkeypatch.delenv("NIGHTWATCH_MODEL", raising=False)
    yield seen
    server.shutdown()


@pytest.mark.parametrize("agent,calls", [("single", 1), ("multi", 4)])
def test_gemini_api_runs_end_to_end(gemini, tmp_path, agent, calls):
    telemetry = write_data(tmp_path, [log_line(30, "database query timed out")])
    model = make_model(load_llm_settings())
    result = asyncio.run(run_investigation(ALERT, telemetry, model, agent=agent))
    assert (result.status, result.llm_calls) == ("ok", calls)
    assert (result.input_tokens, result.output_tokens) == (7 * calls, 3 * calls)
    assert all("models/gemini-3.8-flash:generateContent" in path for path in gemini["paths"])


@pytest.fixture
def slept(monkeypatch):
    """Records our retry waits instead of sitting through them."""
    waits = []

    async def no_sleep(seconds):
        waits.append(seconds)

    async def send(request, tokens, pacer, name="model"):
        return await rate_limit.send(request, tokens, pacer, sleep=no_sleep, name=name)

    monkeypatch.setattr("nightwatch.agents.llm.send", send)
    return waits


def test_a_gemini_quota_refusal_counts_as_rate_limited(gemini, tmp_path, slept):
    gemini["status"] = 429
    telemetry = write_data(tmp_path, [log_line(30, "database query timed out")])
    model = make_model(load_llm_settings())
    result = asyncio.run(run_investigation(ALERT, telemetry, model))
    assert result.status == "rate_limited"


def test_gemini_retries_are_ours_and_counted_as_waiting(gemini, tmp_path, slept):
    gemini["first"] = [503]
    telemetry = write_data(tmp_path, [log_line(30, "database query timed out")])
    model = make_model(load_llm_settings())
    result = asyncio.run(run_investigation(ALERT, telemetry, model))
    assert (result.status, result.llm_calls) == ("ok", 1)
    assert len(gemini["paths"]) == 2  # the 503, then the same request again
    assert slept == [2.0] and result.wait_seconds == 2.0


def test_the_google_library_does_not_retry_by_itself(gemini, tmp_path, slept):
    gemini["status"] = 503
    telemetry = write_data(tmp_path, [log_line(30, "database query timed out")])
    model = make_model(load_llm_settings())
    with pytest.raises(Exception, match="quota"):
        asyncio.run(run_investigation(ALERT, telemetry, model))
    # One try, and three of ours. If the library retried too, there would be more requests.
    assert len(gemini["paths"]) == 4 and slept == [2.0, 4.0, 8.0]
