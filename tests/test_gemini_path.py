"""LLM_PROVIDER=gemini_api from end to end, against a stand-in server on this machine.

The real Google library builds and reads every request. Nothing leaves the laptop."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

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
    seen = {"paths": [], "status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["paths"].append(self.path)
            if seen["status"] == 200:
                reply = reply_to(body)
            else:
                reply = {"error": {"code": seen["status"], "message": "quota"}}
            data = json.dumps(reply).encode()
            self.send_response(seen["status"])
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


def test_a_gemini_quota_refusal_counts_as_rate_limited(gemini, tmp_path):
    gemini["status"] = 429
    telemetry = write_data(tmp_path, [log_line(30, "database query timed out")])
    model = make_model(load_llm_settings())
    result = asyncio.run(run_investigation(ALERT, telemetry, model))
    assert result.status == "rate_limited"
