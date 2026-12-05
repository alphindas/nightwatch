"""The Lambda function "nightwatch": CloudWatch alarm -> SNS -> here -> report by SNS email.

Settings (environment variables):
  AWS_REGION                    set by Lambda
  NIGHTWATCH_REPORTS_TOPIC_ARN  where the report goes
  LLM_PROVIDER                  groq or gemini_api
  NIGHTWATCH_AGENT              single (default) or multi
  GROQ_API_KEY_PARAMETER        names of SecureString parameters holding the keys
  GEMINI_API_KEY_PARAMETER      (the keys themselves are never settings)

Nothing is raised once an alarm has been accepted: Lambda must not retry, because every
retry would call the model again. A failed investigation is emailed instead.
It never publishes to the topic that triggers it, so it cannot start itself.
"""

import asyncio
import json
import logging
import os

from nightwatch.agents.report import Alert
from nightwatch.agents.runtime import Limits
from nightwatch.agents.transcript import Transcript
from nightwatch.common import aws_api
from nightwatch.common.masking import mask, mask_text
from nightwatch.investigator import run_investigation

from . import email_report
from .alarm import Ignored, alerts_from_event

# The function may run 900 s. The investigation itself has 240 s plus this much waiting.
RATE_LIMIT_WAIT = 300
MAX_LOG_LINE = 200_000
# provider -> (setting with the parameter's name, setting the model code reads)
KEYS = {
    "groq": ("GROQ_API_KEY_PARAMETER", "GROQ_API_KEY"),
    "gemini_api": ("GEMINI_API_KEY_PARAMETER", "GEMINI_API_KEY"),
}

log = logging.getLogger("nightwatch")
log.setLevel(logging.INFO)


class LogTranscript(Transcript):
    """The transcript, printed into the function's own log with secrets hidden."""

    def __init__(self, write=print) -> None:
        super().__init__(None)
        self.write = write

    def recording(self) -> bool:
        return True

    def _write(self, entry: dict) -> None:
        # Through JSON first, so that dates and the like become text that can be masked.
        clean = mask(json.loads(json.dumps(entry, default=str)))
        self.write(json.dumps({"transcript": clean})[:MAX_LOG_LINE])


def load_model(region: str, ssm=None):
    """Fetch the chosen provider's key from Parameter Store and build the model."""
    from nightwatch.agents.llm import load_llm_settings, make_model

    provider = os.getenv("LLM_PROVIDER", "")
    if provider not in KEYS:
        raise ValueError(f"on Lambda, LLM_PROVIDER must be one of {list(KEYS)}, not {provider!r}")
    parameter_setting, key_setting = KEYS[provider]
    name = os.getenv(parameter_setting, "")
    if not name:
        raise ValueError(f"{parameter_setting} is not set")
    ssm = ssm or aws_api.make_client("ssm", region)
    reply = ssm.get_parameter(Name=name, WithDecryption=True)
    os.environ[key_setting] = reply["Parameter"]["Value"]  # only in this process's memory
    return make_model(load_llm_settings())


def make_telemetry(region: str):
    from nightwatch.common.telemetry_aws import AwsTelemetry

    return AwsTelemetry(region)  # refuses any role but nightwatch-investigator


def publisher(region: str, topic: str, sns=None):
    def publish(subject: str, message: str) -> None:
        client = sns or aws_api.make_client("sns", region)
        client.publish(TopicArn=topic, Subject=subject, Message=message)

    return publish


async def investigate_and_report(alert: Alert, region: str, publish, model_for, telemetry_for):
    try:
        telemetry = telemetry_for(region)  # first: no key is read under the wrong role
        model = model_for(region)
        result = await run_investigation(
            alert,
            telemetry,
            model,
            Limits(rate_limit_wait=RATE_LIMIT_WAIT),
            transcript=LogTranscript(),
        )
        subject = email_report.subject(alert, result)
        message = email_report.body(alert, result)
    except Exception as problem:  # noqa: BLE001  tell a person, and do not let Lambda retry
        error = mask_text(f"{type(problem).__name__}: {problem}")[:500]
        log.warning("investigation failed: %s", error)
        subject = f"NightWatch: {alert.service}: investigation failed"
        message = (
            f"The alarm for {alert.service} at {alert.time:%Y-%m-%d %H:%M:%S} UTC was received, "
            f"but the investigation failed:\n{error}\n\nLook at the service yourself.\n"
            f"{email_report.WHERE_IS_THE_REST}\n"
        )
    publish(subject, message)


def handle(event: dict, region: str, publish, model_for=load_model, telemetry_for=make_telemetry):
    investigated = 0
    for alert in alerts_from_event(event):
        if isinstance(alert, Ignored):
            log.info("ignored: %s", alert)
            continue
        asyncio.run(investigate_and_report(alert, region, publish, model_for, telemetry_for))
        investigated += 1
    return {"investigated": investigated}


def handler(event, context):
    region = os.environ["AWS_REGION"]
    publish = publisher(region, os.environ["NIGHTWATCH_REPORTS_TOPIC_ARN"])
    return handle(event, region, publish)
