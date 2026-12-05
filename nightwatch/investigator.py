"""The one way to start an investigation, whoever asks: the Lambda or the eval runner.

NIGHTWATCH_AGENT chooses: single (default) or multi.
"""

import os

from nightwatch.agents import multi_agent, single_agent
from nightwatch.agents.report import Alert, Result
from nightwatch.agents.runtime import Limits
from nightwatch.agents.transcript import Transcript
from nightwatch.common.telemetry import Telemetry

AGENTS = {"single": single_agent.investigate, "multi": multi_agent.investigate}


def chosen_agent(name: str | None = None) -> str:
    name = name or os.getenv("NIGHTWATCH_AGENT") or "single"
    if name not in AGENTS:
        raise ValueError(f"NIGHTWATCH_AGENT must be one of {list(AGENTS)}, not {name!r}")
    return name


async def run_investigation(
    alert: Alert,
    telemetry: Telemetry,
    model,
    limits: Limits | None = None,
    transcript: Transcript | None = None,
    agent: str | None = None,
) -> Result:
    run = AGENTS[chosen_agent(agent)]
    return await run(alert, telemetry, model, limits, transcript)
