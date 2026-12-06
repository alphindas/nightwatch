"""Rate limits, against a fake Groq server on this machine. No model is called."""

import asyncio
import json

import pytest

from evals import runner, scoreboard
from nightwatch.agents import rate_limit
from nightwatch.agents.llm import cost_usd
from nightwatch.agents.rate_limit import Pacer, wait_asked_for
from tests.test_evals import scenario
from tests.test_format_retries import good_call, groq, run_agent  # noqa: F401  (fixture)


def limited(wait="2s"):
    message = (
        "Rate limit reached for model `openai/gpt-oss-120b` on tokens per minute (TPM): "
        f"Limit 8000, Used 6443, Requested 5433. Please try again in {wait}."
    )
    return 429, {"error": {"message": message, "type": "tokens", "code": "rate_limit_exceeded"}}


@pytest.fixture
def slept(monkeypatch):
    """Records the waits instead of sitting through them."""
    waits = []
    real_send = rate_limit.send

    async def no_sleep(seconds):
        waits.append(seconds)

    async def send(request, tokens, pacer, name="model"):
        return await real_send(request, tokens, pacer, sleep=no_sleep, name=name)

    monkeypatch.setattr("nightwatch.agents.llm.send", send)
    return waits


def test_waits_as_told_then_retries_without_using_a_model_call(tmp_path, groq, slept):  # noqa: F811
    build, received = groq
    result = run_agent(tmp_path, build(limited("2s"), limited("2s"), good_call()))

    assert (result.status, result.llm_calls, len(received)) == ("ok", 1, 3)
    assert slept == [3.0, 3.0]  # 2 s asked for, plus 1 s margin
    assert result.wait_seconds == 6.0
    assert result.seconds < 6  # the (skipped) waiting is not part of the time to report


def test_past_the_cap_the_scenario_is_rate_limited_and_can_be_rerun(tmp_path, groq, slept):  # noqa: F811
    build, received = groq
    model = build(limited("50s"))
    first = tmp_path / "first"
    results = asyncio.run(runner.run_evals([scenario("tx-bad-currency")], model, "groq", first))

    row = results["scenarios"][0]
    assert (row["status"], row["valid"]) == ("rate_limited", False)
    assert slept == [51.0] * 5 and len(received) == 6  # a sixth wait would pass the 300 s
    table = scoreboard.render(results)
    assert "| Rate limited (not scored) | 1 |" in table and "| rate_limited |" in table

    again = asyncio.run(
        runner.run_evals(
            [scenario("tx-bad-currency")],
            build(good_call()),
            "groq",
            tmp_path / "second",
            old_folder=first,
        )
    )
    assert [r["status"] for r in again["scenarios"]] == ["ok"]
    assert again["rerun_of"] == "first"


def test_a_rerun_keeps_scored_rows_and_refuses_another_model(tmp_path):
    rows = [{"id": "a", "valid": True}, {"id": "b", "valid": False}]
    saved = {"provider": "groq", "model": "m", "scenarios": rows}
    (tmp_path / "results.json").write_text(json.dumps(saved))
    assert runner.load_for_rerun(tmp_path, "groq", "m") == ({"a": rows[0]}, ["b"])
    with pytest.raises(ValueError, match="must not be mixed"):
        runner.load_for_rerun(tmp_path, "groq", "other")
    # A run stopped part way: what it never reached is run too.
    (tmp_path / "results.json").write_text(json.dumps({**saved, "planned": ["a", "b", "c"]}))
    assert runner.load_for_rerun(tmp_path, "groq", "m")[1] == ["b", "c"]


def test_pause_between_scenarios_only(tmp_path, monkeypatch):
    async def fake_evaluate(chosen, folder, model, agent):
        return {"id": chosen.id, "valid": False, "problems": [], "truth": "-"}

    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(runner, "evaluate", fake_evaluate)
    chosen = [scenario("tx-bad-currency"), scenario("tx-query-timeout")]
    model = type("M", (), {"model": "m"})()
    asyncio.run(runner.run_evals(chosen, model, "x", tmp_path / "r", 60, sleep=sleep))
    assert pauses == [60]


@pytest.mark.parametrize(
    "text, seconds",
    [("2s", 2), ("29.07s", 29.07), ("1m2.5s", 62.5), ("850ms", 0.85), ("1h2m3s", 3723)],
)
def test_reading_the_time_to_wait(text, seconds):
    assert wait_asked_for(Exception(limited(text)[1]["error"]["message"])) == pytest.approx(seconds)


def test_retry_after_header_and_default():
    error = Exception("slow down")
    assert wait_asked_for(error) == 10
    error.litellm_response_headers = {"retry-after": "7"}
    assert wait_asked_for(error) == 7


def test_pacer_waits_for_room_in_the_last_minute():
    now = [100.0]
    pacer = Pacer(8000, clock=lambda: now[0])
    assert pacer.delay(5000) == 0
    pacer.record(5000)
    now[0] = 110.0
    assert pacer.delay(3000) == 0
    assert pacer.delay(3001) == 50  # until the first request is a minute old
    assert pacer.delay(20_000) == 50  # too big for the budget: goes into an empty window
    now[0] = 160.0
    assert pacer.delay(20_000) == 0


def test_groq_model_names_have_a_price():
    assert cost_usd("groq/openai/gpt-oss-120b", 1_000_000, 1_000_000) == pytest.approx(1.04)
