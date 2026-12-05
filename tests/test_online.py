"""Alarm in, email out. Fakes only: no AWS and no model."""

import json
from datetime import UTC, datetime

import pytest

from nightwatch.common.telemetry import LocalTelemetry
from nightwatch.online import handler as online
from nightwatch.online.alarm import Ignored, alerts_from_event
from tests.scripted_llm import ScriptedLlm, submit


def alarm(**changes) -> dict:
    return {
        "AlarmName": "transactions-errors",
        "NewStateValue": "ALARM",
        "NewStateReason": "Threshold Crossed: 1 datapoint [12.0] was >= the threshold (3.0).",
        "StateChangeTime": "2026-12-05T10:00:00.123+0000",
        "Trigger": {"MetricName": "transactions-errors", "Threshold": 3.0, "Period": 60},
        **changes,
    }


def event(*messages) -> dict:
    return {
        "Records": [
            {"Sns": {"Message": m if isinstance(m, str) else json.dumps(m)}} for m in messages
        ]
    }


def test_an_alarm_becomes_an_alert_with_its_time_and_details():
    (alert,) = alerts_from_event(event(alarm()))
    assert alert.service == "transactions"
    assert alert.time == datetime(2026, 12, 5, 10, 0, 0, 123000, tzinfo=UTC)
    for part in ("transactions-errors", "3 or more ERROR lines in 60 seconds", "Threshold Crossed"):
        assert part in alert.summary


def test_the_supportloop_alarm_maps_to_supportloop():
    (alert,) = alerts_from_event(event(alarm(AlarmName="supportloop-errors")))
    assert alert.service == "supportloop"


@pytest.mark.parametrize(
    "message",
    [
        alarm(NewStateValue="OK"),
        alarm(NewStateValue="INSUFFICIENT_DATA"),
        alarm(AlarmName="something-else"),
        alarm(StateChangeTime="yesterday"),
        "hello",
        "[1]",
    ],
)
def test_everything_else_is_ignored(message):
    (found,) = alerts_from_event(event(message))
    assert isinstance(found, Ignored)


def test_a_reason_that_names_the_lab_or_holds_a_secret_does_not_reach_the_agent():
    (alert,) = alerts_from_event(event(alarm(NewStateReason="chaos test")))
    assert "chaos" not in alert.summary
    (alert,) = alerts_from_event(event(alarm(NewStateReason="password=hunter2hunter2")))
    assert "hunter2" not in alert.summary


def run(messages, tmp_path, model=None, model_for=None):
    sent = []
    model = model or ScriptedLlm(steps=[("get_logs", {"service": "transactions"}), submit()])
    outcome = online.handle(
        event(*messages),
        "ap-southeast-2",
        lambda subject, message: sent.append((subject, message)),
        model_for=model_for or (lambda region: model),
        telemetry_for=lambda region: LocalTelemetry(tmp_path),
    )
    return outcome, sent, model


def test_an_alarm_is_investigated_and_the_report_emailed(tmp_path, capsys):
    outcome, sent, model = run([alarm()], tmp_path)
    assert outcome == {"investigated": 1}
    ((subject, message),) = sent
    assert subject == "NightWatch: transactions: unknown"
    for part in ("CAUSE", "confidence 0%", "needs your approval", "CHECKER FLAGS", "escalate"):
        assert part in message
    assert "**" not in message and "##" not in message
    assert "transactions-errors" in model.requests[0]  # the agent was given the alarm details
    printed = capsys.readouterr().out
    assert '"transcript"' in printed and '"kind": "end"' in printed


def test_nothing_is_sent_or_called_for_an_ok_alarm(tmp_path):
    def no_model(region):
        raise AssertionError("must not be called")

    outcome, sent, _ = run([alarm(NewStateValue="OK")], tmp_path, model_for=no_model)
    assert (outcome, sent) == ({"investigated": 0}, [])


def test_a_failure_is_emailed_not_raised_and_is_masked(tmp_path):
    def broken(region):
        raise RuntimeError("bad key gsk_abcdefgh12345678")

    _, sent, _ = run([alarm()], tmp_path, model_for=broken)
    ((subject, message),) = sent
    assert "investigation failed" in subject
    assert "gsk_" not in message


def test_the_logged_transcript_is_masked():
    lines = []
    online.LogTranscript(lines.append).add("model", parts=[{"text": "token=abcd1234abcd"}])
    assert "abcd1234" not in lines[0] and "(hidden)" in lines[0]


class FakeSsm:
    def __init__(self) -> None:
        self.asked = []

    def get_parameter(self, **arguments):
        self.asked.append(arguments)
        return {"Parameter": {"Value": "not-a-real-key"}}


@pytest.mark.parametrize("provider", ["groq", "gemini_api"])
def test_the_key_is_read_from_the_named_parameter(monkeypatch, provider):
    name_setting, key_setting = online.KEYS[provider]
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv(name_setting, "/nightwatch/some-key")
    monkeypatch.setenv(key_setting, "")
    ssm = FakeSsm()
    assert online.load_model("ap-southeast-2", ssm).model
    assert ssm.asked == [{"Name": "/nightwatch/some-key", "WithDecryption": True}]


def test_only_key_providers_work_on_lambda(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "vertex")
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        online.load_model("ap-southeast-2", FakeSsm())


def test_the_report_is_published_to_the_reports_topic():
    calls = []

    class FakeSns:
        def publish(self, **arguments):
            calls.append(arguments)

    online.publisher("ap-southeast-2", "arn:reports", FakeSns())("s", "m")
    assert calls == [{"TopicArn": "arn:reports", "Subject": "s", "Message": "m"}]
