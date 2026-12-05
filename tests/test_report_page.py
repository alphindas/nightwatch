"""The HTML page. No model is called."""

import asyncio
import re
import sys

from nightwatch.agents.single_agent import investigate
from nightwatch.agents.transcript import Transcript, read
from scripts import report_page
from tests.scripted_llm import ScriptedLlm, submit
from tests.test_agent import ALERT, log_line, write_data

NASTY = '<script>alert(1)</script><img src="https://example.com/x">'
OTHER = {
    "service": "transactions",
    "category": "slow_dependency",
    "reason": "No slow queries.",
    "evidence_ids": [],
}


def make(tmp_path, steps):
    telemetry = write_data(tmp_path, [log_line(30, NASTY)])
    path = tmp_path / "t.jsonl"
    asyncio.run(investigate(ALERT, telemetry, ScriptedLlm(steps=steps), None, Transcript(path)))
    return path


def test_the_page_shows_the_investigation_and_escapes_everything(tmp_path):
    steps = [
        ("get_logs", {"service": "transactions"}),
        submit(evidence_ids=["L1", "L99"], ruled_out=[OTHER]),
    ]
    html = report_page.page(read(make(tmp_path, steps)))
    for expected in (
        "get_logs",
        "1 results: L1 to L1",
        "NEVER SHOWN",
        "cites L99",
        "No slow queries.",
        "human approval",
        "&lt;script&gt;",
    ):
        assert expected in html
    assert "<script" not in html and "<img" not in html
    assert not re.search(r"<(a|link|iframe)\b|\ssrc=\"http|href=", html)
    assert "default-src 'none'" in html


def test_no_report_and_old_runs_are_said_plainly(tmp_path):
    entries = read(make(tmp_path, ["no idea"]))
    assert "No report" in report_page.page(entries)
    assert "reminded to submit" in report_page.page(entries)
    old = read(make_old(tmp_path))
    old[-1]["result"].pop("unverified_claims")
    assert "before reports were checked" in report_page.page(old)


def make_old(tmp_path):
    (tmp_path / "old").mkdir()
    return make(tmp_path / "old", [submit()])


def test_the_command_writes_the_file(tmp_path, monkeypatch):
    path = make(tmp_path, [submit()])
    monkeypatch.setattr(sys, "argv", ["report_page", str(path)])
    report_page.main()
    assert (tmp_path / "t.html").read_text().startswith("<!doctype html>")
