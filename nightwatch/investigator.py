"""The one way to start an investigation, whoever asks: the Lambda or the eval runner."""

from nightwatch.agents.report import Alert, Result
from nightwatch.agents.single_agent import Limits, investigate
from nightwatch.agents.transcript import Transcript
from nightwatch.common.telemetry import Telemetry


async def run_investigation(
    alert: Alert,
    telemetry: Telemetry,
    model,
    limits: Limits | None = None,
    transcript: Transcript | None = None,
) -> Result:
    return await investigate(alert, telemetry, model, limits, transcript)
