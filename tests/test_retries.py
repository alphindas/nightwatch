"""Our own retries: backoff is waiting, not working. Against a fake Groq server on this
machine (the Gemini side is in test_gemini_path.py). No model is called."""

import logging

import pytest

from nightwatch.agents import rate_limit
from nightwatch.agents.rate_limit import Pacer, Waits, current_waits, describe, send
from nightwatch.agents.single_agent import Limits, investigate
from tests.test_format_retries import good_call, groq, run_agent  # noqa: F401  (fixture)

OVERLOADED = (503, {"error": {"message": "The model is overloaded.", "type": "server_error"}})
BAD_KEY = (401, {"error": {"message": "Invalid API key", "type": "invalid_request_error"}})


@pytest.fixture
def slept(monkeypatch):
    waits = []

    async def no_sleep(seconds):
        waits.append(seconds)

    async def fake_send(request, tokens, pacer, name="model"):
        return await send(request, tokens, pacer, sleep=no_sleep, name=name)

    monkeypatch.setattr("nightwatch.agents.llm.send", fake_send)
    return waits


def test_retry_time_goes_into_wait_seconds(tmp_path, groq, slept):  # noqa: F811
    build, received = groq
    result = run_agent(tmp_path, build(OVERLOADED, OVERLOADED, good_call()))
    assert (result.status, result.llm_calls, len(received)) == ("ok", 1, 3)
    assert slept == [2.0, 4.0]  # LiteLLM sent nothing by itself in between
    assert result.wait_seconds == 6.0


def test_the_time_limit_does_not_run_while_waiting(tmp_path, groq, monkeypatch):  # noqa: F811
    """A real sleep of 1.5 s inside a time limit of 1 s still ends as "ok"."""
    monkeypatch.setattr(rate_limit, "BACKOFF_START", 1.5)
    build, _ = groq
    import asyncio
    from datetime import UTC, datetime

    from nightwatch.agents.report import Alert
    from nightwatch.common.telemetry import LocalTelemetry

    alert = Alert(service="transactions", summary="x", time=datetime(2026, 12, 4, 10, tzinfo=UTC))
    model = build(OVERLOADED, good_call())
    result = asyncio.run(investigate(alert, LocalTelemetry(tmp_path), model, Limits(seconds=1)))
    assert result.status == "ok"
    assert result.wait_seconds == 1.5
    assert result.seconds < 1  # the waiting is not in the time that was limited


def test_it_gives_up_after_three_retries_and_other_errors_are_not_retried(tmp_path, groq, slept):  # noqa: F811
    build, received = groq
    with pytest.raises(Exception, match="overloaded"):
        run_agent(tmp_path, build(OVERLOADED))
    assert len(received) == 4 and slept == [2.0, 4.0, 8.0]

    slept.clear()
    received.clear()
    with pytest.raises(Exception, match="Invalid API key"):
        run_agent(tmp_path, build(BAD_KEY))
    assert len(received) == 1 and slept == []


def test_every_failed_attempt_is_logged_with_its_status_and_message(tmp_path, groq, slept, caplog):  # noqa: F811
    build, _ = groq
    secret_error = (
        503,
        {
            "error": {
                "message": "overloaded; key gsk_abcdef1234567890 Authorization: Bearer abc123def456"
            }
        },
    )
    with caplog.at_level(logging.WARNING, logger="nightwatch"):
        run_agent(tmp_path, build(secret_error, OVERLOADED, good_call()))
    failed = [r.getMessage() for r in caplog.records if "call failed" in r.getMessage()]
    assert len(failed) == 2
    assert "attempt 1" in failed[0] and "HTTP 503" in failed[0] and "overloaded" in failed[0]
    assert "attempt 2" in failed[1] and "The model is overloaded." in failed[1]
    everything = caplog.text
    assert "gsk_abcdef1234567890" not in everything and "abc123def456" not in everything
    assert "(hidden)" in failed[0]


def test_describe_masks_secrets_and_is_short():
    error = RuntimeError("bad key gsk_abcdef1234567890 " + "x" * 2000)
    text = describe(error)
    assert "gsk_abcdef1234567890" not in text and len(text) < 600


def test_outside_an_investigation_nothing_is_retried():
    import asyncio

    calls = []

    async def request():
        calls.append(1)
        raise ConnectionError("down")

    assert current_waits.get() is None
    with pytest.raises(ConnectionError):
        asyncio.run(send(request, 0, Pacer(0)))
    assert len(calls) == 1


def test_a_dropped_connection_is_backed_off_and_counted():
    import asyncio

    calls, slept = [], []

    async def request():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("reset by peer")
        return "answer"

    async def no_sleep(seconds):
        slept.append(seconds)

    async def go():
        waits = Waits(cap=100)
        current_waits.set(waits)
        return await send(request, 0, Pacer(0), sleep=no_sleep), waits

    answer, waits = asyncio.run(go())
    assert answer == "answer" and slept == [2.0] and waits.total == 2.0
