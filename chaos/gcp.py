"""Run a scenario against the services you deployed on Cloud Run.

  python -m chaos.runner --gcp tx-memory-leak

Only scenarios that need NO deploy can run here: deploys are done by hand. The runner sends
healthy traffic, flips the switch, sends the traffic again, switches it off, then checks the
expected evidence in Cloud Logging and Cloud Monitoring.

transactions is private, so every request carries an ID token:
  on your laptop    export NIGHTWATCH_ID_TOKEN=$(gcloud auth print-identity-token)
  on Google Cloud   fetched automatically for the service account
Your account (or that service account) needs roles/run.invoker on the service.

Settings: TRANSACTIONS_URL and TRANSACTIONS_ADMIN_TOKEN, GCP_PROJECT_ID, GCP_REGION, and for
scenarios that involve supportloop also SUPPORTLOOP_URL (and SUPPORTLOOP_ADMIN_TOKEN).
"""

import asyncio
import os
from datetime import UTC, datetime

import httpx2
from google.auth.transport.requests import Request
from google.oauth2 import id_token

from nightwatch.common.telemetry_gcp import GcpTelemetry

from .runner import DEFAULT_LOAD, ScenarioRun, check_run, send_traffic
from .scenario import SERVICES, Scenario, load_scenarios

# Logs and metrics take a while to arrive, and Cloud Run samples its metrics once a minute.
SETTLE_SECONDS = 150


def id_token_for(url: str) -> str:
    # A token printed by gcloud, for running from a laptop. It is for development only.
    given = os.getenv("NIGHTWATCH_ID_TOKEN", "")
    return given or id_token.fetch_id_token(Request(), url)


class CloudService:
    def __init__(self, name: str, url: str, admin_token: str = "", transport=None) -> None:
        if not url.startswith("https://"):
            raise ValueError(f"the {name} address must start with https:// (got {url!r})")
        self.name = name
        self.url = url.rstrip("/")
        self.admin_token = admin_token
        self.transport = transport  # only used by tests

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {id_token_for(self.url)}"}

    async def call(self, method: str, path: str, **options) -> httpx2.Response:
        async with httpx2.AsyncClient(
            base_url=self.url, transport=self.transport, timeout=60
        ) as client:
            headers = {**self.headers(), **options.pop("headers", {})}
            return await client.request(method, path, headers=headers, **options)

    async def check_reachable(self) -> None:
        """Fail early and clearly, instead of sending traffic that is all refused."""
        response = await self.call("GET", "/health")
        if response.status_code in (401, 403):
            raise RuntimeError(
                f"{self.name} refused the ID token ({response.status_code}). Does this account "
                "have roles/run.invoker on it, and is the token less than an hour old?"
            )
        response.raise_for_status()

    async def switch(self, values: dict) -> None:
        response = await self.call(
            "POST", "/admin/chaos", json=values, headers={"X-Chaos-Token": self.admin_token}
        )
        response.raise_for_status()

    async def reset(self) -> None:
        response = await self.call(
            "DELETE", "/admin/chaos", headers={"X-Chaos-Token": self.admin_token}
        )
        response.raise_for_status()


def why_not_supported(scenario: Scenario, services: dict) -> str:
    """Empty if this scenario can run here."""
    if scenario.deploy or scenario.harmless_deploy:
        return "it needs a deploy, which is done by hand"
    needed = {scenario.alert.service, scenario.switch.service, *scenario.traffic}
    needed |= {evidence.service for evidence in scenario.expected_evidence}
    missing = sorted(needed - set(services))
    if missing:
        return f"no address for {', '.join(missing)}"
    if not services[scenario.switch.service].admin_token:
        return f"no admin token for {scenario.switch.service}"
    return ""


async def send_cloud_traffic(services: dict, scenario: Scenario) -> None:
    loads = {**DEFAULT_LOAD, **scenario.traffic}
    await asyncio.gather(
        *(
            send_traffic(service, loads[name], service.headers(), service.transport)
            for name, service in services.items()
        )
    )


async def run_gcp_scenario(
    scenario: Scenario, services: dict, settle: float = SETTLE_SECONDS, sleep=asyncio.sleep
) -> ScenarioRun:
    reason = why_not_supported(scenario, services)
    if reason:
        raise ValueError(f"{scenario.id} cannot run in gcp mode: {reason}")
    for service in services.values():
        await service.check_reachable()
    target = services[scenario.switch.service]
    await target.reset()  # start healthy, whatever was left on before

    start = datetime.now(UTC)
    await send_cloud_traffic(services, scenario)
    await sleep(settle)
    break_time = datetime.now(UTC)
    try:
        await target.switch(scenario.switch.values)
        await send_cloud_traffic(services, scenario)
        await sleep(settle)
    finally:
        await target.reset()  # never leave a live service broken
    return ScenarioRun(None, start, break_time, datetime.now(UTC))


def services_from_environment() -> dict:
    services = {}
    for name in SERVICES:
        url = os.getenv(f"{name.upper()}_URL", "")
        if url:
            token = os.getenv(f"{name.upper()}_ADMIN_TOKEN", "")
            services[name] = CloudService(name, url, token)
    return services


async def main(ids: list[str]) -> int:
    if not ids:
        raise SystemExit("name the scenario(s): gcp mode never runs everything by accident")
    scenarios = load_scenarios(ids)
    try:
        services = services_from_environment()
    except ValueError as problem:
        raise SystemExit(str(problem)) from None
    for scenario in scenarios:
        reason = why_not_supported(scenario, services)
        if reason:
            raise SystemExit(f"{scenario.id} cannot run in gcp mode: {reason}")
    project, region = os.getenv("GCP_PROJECT_ID", ""), os.getenv("GCP_REGION", "")
    if not project or not region:
        raise SystemExit("set GCP_PROJECT_ID and GCP_REGION")

    print("This deliberately BREAKS your live services for a few minutes per scenario:")
    for name, service in services.items():
        print(f"  {name}: {service.url}")
    if input("Type yes to continue: ").strip().lower() != "yes":
        raise SystemExit("Stopped. Nothing was sent.")

    failed = 0
    for scenario in scenarios:
        run = await run_gcp_scenario(scenario, services)
        telemetry = GcpTelemetry(project, region)
        problems = await check_run(telemetry, run, scenario)
        failed += bool(problems)
        print(
            f"{'FAIL' if problems else 'ok  '} {scenario.id} "
            f"({telemetry.removed_line_count} lines hidden)"
        )
        for problem in problems:
            print(f"     {problem}")
        print(
            f"     window: {run.start:%H:%M:%S} to {run.end:%H:%M:%S} UTC, "
            f"broke at {run.break_time:%H:%M:%S}"
        )
    return 1 if failed else 0
