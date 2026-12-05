"""Read a CloudWatch alarm notification, as SNS delivers it.

Only a change to ALARM, of an alarm we know, starts an investigation. Everything else is
ignored. The message is data: nothing in it is ever treated as an instruction.
"""

import json
from datetime import datetime

from nightwatch.agents.report import Alert
from nightwatch.common.lab_filter import mentions_lab
from nightwatch.common.masking import mask_text

# The alarms made in docs/aws.md, and the service each one watches.
ALARM_SERVICES = {
    "transactions-errors": "transactions",
    "supportloop-errors": "supportloop",
}
MAX_REASON = 300


class Ignored(Exception):
    """Not something to investigate. The text says why."""


def alerts_from_event(event: dict) -> list:
    """One entry per SNS record: an Alert, or an Ignored saying why not."""
    found = []
    for record in event.get("Records") or []:
        try:
            found.append(alert_from_message(record["Sns"]["Message"]))
        except Ignored as why:
            found.append(why)
        except (KeyError, TypeError, ValueError) as problem:
            found.append(Ignored(f"not a CloudWatch alarm message: {type(problem).__name__}"))
    return found


def alert_from_message(text: str) -> Alert:
    message = json.loads(text)
    if not isinstance(message, dict):
        raise Ignored("not a CloudWatch alarm message")
    name, state = message.get("AlarmName"), message.get("NewStateValue")
    if state != "ALARM":
        raise Ignored(f"state is {state!r}, not ALARM")
    if name not in ALARM_SERVICES:
        raise Ignored(f"unknown alarm {str(name)[:100]!r}")
    # The incident time: when the alarm changed state, e.g. 2026-12-05T10:00:00.123+0000
    time = datetime.fromisoformat(message["StateChangeTime"])
    if time.tzinfo is None:
        raise Ignored("StateChangeTime has no time zone")
    return Alert(service=ALARM_SERVICES[name], summary=summary(name, message), time=time)


def summary(name: str, message: dict) -> str:
    """The alarm's details, in words, for the agent."""
    service = ALARM_SERVICES[name]
    text = f"CloudWatch alarm {name} fired: {service} is logging errors."
    trigger = message.get("Trigger") or {}
    threshold, period = trigger.get("Threshold"), trigger.get("Period")
    if isinstance(threshold, (int, float)) and isinstance(period, (int, float)):
        text += f" The alarm fires at {threshold:g} or more ERROR lines in {period:g} seconds."
    reason = mask_text(str(message.get("NewStateReason") or ""))[:MAX_REASON]
    if reason and not mentions_lab(reason):
        text += f" CloudWatch's reason: {reason}"
    return text
