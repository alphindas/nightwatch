"""Run a scenario against the services you deployed on AWS Lambda.

  python -m chaos.runner --aws tx-memory-leak

It uses two roles, and neither is your full-access login:
  nightwatch-lab           sends the traffic and flips the switches. It may only call the
                           two function URLs.
  nightwatch-investigator  reads the logs, metrics and versions to check the result.
                           Select it with AWS_PROFILE; the lab profile is found by name.

Deploys stay manual: when a scenario needs one, the runner says what to change, waits until
you press Enter, checks that it really is live, and later asks you to move "live" back.

Settings: AWS_REGION, TRANSACTIONS_URL, TRANSACTIONS_ADMIN_TOKEN, and for scenarios that
involve supportloop also SUPPORTLOOP_URL and SUPPORTLOOP_ADMIN_TOKEN.
"""

import asyncio
import os
from collections import Counter
from datetime import UTC, datetime

import boto3
import httpx2
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError

from nightwatch.common import aws_api
from nightwatch.common.telemetry_aws import AwsTelemetry

from .gcp import CloudService
from .runner import HEALTHY_SETTINGS, ScenarioRun, check_run, send_traffic
from .scenario import SERVICES, Load, Scenario, load_scenarios

LAB_ROLE = "nightwatch-lab"

# Your account runs at most 10 copies of everything together, and every chat can call
# transactions too: 4 + 2 + 2 stays under that. More would be refused with 429.
AWS_LOAD = {
    "transactions": Load(requests=60, concurrency=4),
    "supportloop": Load(requests=24, concurrency=2),
}
# These replace the load for the whole run. For the two memory scenarios only transactions
# gets traffic, one request at a time, so that it piles up in as few copies as possible.
AWS_SCENARIO_LOAD = {
    "tx-pool-too-small": {**AWS_LOAD, "transactions": Load(requests=100, concurrency=4)},
    "tx-unbounded-cache": {"transactions": Load(requests=400, concurrency=1)},
    "tx-memory-leak": {"transactions": Load(requests=200, concurrency=1)},
}
# Settings the healthy functions must have on AWS, on top of the ordinary healthy values.
AWS_SETTINGS = {
    "transactions": {"QUERIES_PER_REQUEST": "8", "MEMORY_WARN_MB": "150"},
    "supportloop": {},
}

SETTLE_SECONDS = 150  # logs and metrics take a while to arrive
# After warming up, long enough that cold starts fall in an earlier minute than the traffic.
WARM_SECONDS = 90
SWITCH_SECONDS = 10  # every copy reads the shared switches again within 5 seconds


class Stopped(Exception):
    pass


class SignedBy(httpx2.Auth):
    """Signs each request, body included, with the lab role (AWS Signature Version 4)."""

    requires_request_body = True

    def __init__(self, credentials, region: str) -> None:
        self.credentials = credentials
        self.region = region

    def auth_flow(self, request):
        signable = AWSRequest(method=request.method, url=str(request.url), data=request.content)
        frozen = self.credentials.get_frozen_credentials()
        SigV4Auth(frozen, "lambda", self.region).add_auth(signable)
        request.headers.update(dict(signable.headers))
        yield request


def lab_auth(region: str, session=None) -> SignedBy:
    """Log in with the lab profile, and refuse if that is not really the lab role."""
    profile = os.getenv("NIGHTWATCH_LAB_PROFILE") or LAB_ROLE
    try:
        session = session or boto3.session.Session(profile_name=profile, region_name=region)
        arn = session.client("sts").get_caller_identity()["Arn"]
        credentials = session.get_credentials()
    except (BotoCoreError, ClientError) as problem:
        raise aws_api.WrongRole(
            f"cannot log in with the AWS profile {profile!r}: {problem}\n"
            "See infra/aws/README.md for how to create it."
        ) from None
    if aws_api.role_name(arn) != LAB_ROLE:
        who = aws_api.role_name(arn) or arn.rsplit(":", 1)[-1]
        raise aws_api.WrongRole(
            f"the profile {profile!r} is logged in as {who}, not as {LAB_ROLE}. "
            "See infra/aws/README.md."
        )
    return SignedBy(credentials, region)


class LambdaService(CloudService):
    def __init__(self, name, url, admin_token="", auth=None, transport=None) -> None:
        super().__init__(name, url, admin_token, transport)
        self.auth = auth

    def headers(self) -> dict:
        return {}  # the signature is added by self.auth, once the body is known

    async def call(self, method: str, path: str, **options) -> httpx2.Response:
        async with httpx2.AsyncClient(
            base_url=self.url, transport=self.transport, auth=self.auth, timeout=60
        ) as client:
            return await client.request(method, path, **options)

    async def check_reachable(self) -> None:
        response = await self.call("GET", "/health")
        if response.status_code == 403:
            raise RuntimeError(
                f"{self.name} refused the signed call (403). Does the {LAB_ROLE} policy allow "
                "both lambda:InvokeFunctionUrl and lambda:InvokeFunction on it?"
            )
        response.raise_for_status()


def loads_for(scenario: Scenario, services: dict) -> dict:
    loads = AWS_SCENARIO_LOAD.get(scenario.id, AWS_LOAD)
    return {name: load for name, load in loads.items() if name in services}


def why_not_supported(scenario: Scenario, services: dict) -> str:
    """Empty if this scenario can run here."""
    needed = {scenario.alert.service} | {e.service for e in scenario.expected_evidence}
    needed |= {
        part.service
        for part in (scenario.switch, scenario.deploy, scenario.harmless_deploy)
        if part
    }
    missing = sorted(needed - set(services))
    if missing:
        return f"no address for {', '.join(missing)}"
    if scenario.switch and not services[scenario.switch.service].admin_token:
        return f"no admin token for {scenario.switch.service}"
    return ""


# ---------- what is deployed ----------


async def serving(telemetry, service: str):
    """The revision that takes the traffic now."""
    for deploy in await telemetry.get_deploys(service, limit=100):
        if deploy.serving:
            return deploy
    raise ValueError(f"cannot see which {service} version the alias 'live' points at")


def differences(settings: dict, wanted: dict) -> list[str]:
    return [
        f"{name} is {settings.get(name, '(not set)')}, expected {wanted.get(name, '(not set)')}"
        for name in sorted({*settings, *wanted})
        if settings.get(name) != wanted.get(name)
    ]


def not_healthy(service: str, settings: dict) -> list[str]:
    """What is wrong with a service's settings before a run starts."""
    wrong = [
        f"{name} must be set to {value}"
        for name, value in AWS_SETTINGS[service].items()
        if settings.get(name) != value
    ]
    wrong += [
        f"{name} is {settings[name]}, the healthy value is {value}"
        for name, value in HEALTHY_SETTINGS[service].items()
        if name not in AWS_SETTINGS[service] and settings.get(name, value) != value
    ]
    if "ADMIN_TOKEN" in settings:  # anyone who may read settings could read it
        wrong.append("ADMIN_TOKEN must not be a setting: use ADMIN_TOKEN_PARAMETER")
    return wrong


def confirm(ask, instructions: str) -> None:
    if ask(f"\n{instructions}\nPress Enter when done, or type stop: ").strip().lower() == "stop":
        raise Stopped("stopped by you")


async def wait_for_deploy(telemetry, service, wanted: dict, changes: dict, ask) -> None:
    listed = ", ".join(f"{name}={value}" for name, value in changes.items())
    instructions = (
        f"DEPLOY BY HAND: publish a new {service} version with {listed} (keep every other "
        "setting as the live version has it) and point the alias 'live' at it."
    )
    while True:
        confirm(ask, instructions)
        wrong = differences((await serving(telemetry, service)).settings, wanted)
        if not wrong:
            return
        print("The live version is not right yet: " + "; ".join(wrong))


async def wait_for_rollback(telemetry, original, ask) -> None:
    version = original.revision.rsplit("-", 1)[-1].lstrip("0")
    instructions = (
        f"ROLL BACK BY HAND: point the alias 'live' of {original.service} back at version "
        f"{version} ({original.revision}). Until you do, the service stays changed."
    )
    while True:
        confirm(ask, instructions)
        now = await serving(telemetry, original.service)
        if now.revision == original.revision:
            return
        print(f"'live' still points at {now.revision}")


# ---------- the run ----------


async def warm_up(services: dict, loads: dict) -> None:
    """Start as many copies as the traffic will use, so cold starts are not measured."""
    await asyncio.gather(
        *(
            services[name].call("GET", "/health")
            for name, load in loads.items()
            for _ in range(load.concurrency)
        )
    )


async def send_aws_traffic(services: dict, loads: dict) -> None:
    results = await asyncio.gather(
        *(
            send_traffic(
                services[name], load, transport=services[name].transport, auth=services[name].auth
            )
            for name, load in loads.items()
        )
    )
    total = sum(results, Counter())
    # These never reach the app, so its logs would not show them.
    if total[429] or total[403]:
        print(f"WARNING: {total[429]} requests throttled (429), {total[403]} refused (403)")


async def run_aws_scenario(
    scenario: Scenario,
    services: dict,
    telemetry,
    settle: float = SETTLE_SECONDS,
    sleep=asyncio.sleep,
    ask=input,
) -> ScenarioRun:
    reason = why_not_supported(scenario, services)
    if reason:
        raise ValueError(f"{scenario.id} cannot run in aws mode: {reason}")
    loads = loads_for(scenario, services)
    for name in loads:
        await services[name].check_reachable()
        if services[name].admin_token:
            await services[name].reset()  # start healthy, whatever was left on before
        wrong = not_healthy(name, (await serving(telemetry, name)).settings)
        if wrong:
            raise ValueError(f"{name} is not healthy to start with: " + "; ".join(wrong))

    if scenario.switch:
        settings = (await serving(telemetry, scenario.switch.service)).settings
        if "RUNTIME_FLAGS_PARAMETER" not in settings:
            raise ValueError(
                f"{scenario.switch.service} has no RUNTIME_FLAGS_PARAMETER, so a switch would "
                "reach only one of its copies"
            )

    change = scenario.deploy or scenario.harmless_deploy
    original = await serving(telemetry, change.service) if change else None
    wanted = {**original.settings, **change.settings} if change else {}

    async def measure():
        await send_aws_traffic(services, loads)
        await sleep(settle)

    try:
        if scenario.harmless_deploy:
            await wait_for_deploy(telemetry, change.service, wanted, change.settings, ask)
        await warm_up(services, loads)
        await sleep(WARM_SECONDS)
        start = datetime.now(UTC)
        await measure()

        if scenario.deploy:
            await wait_for_deploy(telemetry, change.service, wanted, change.settings, ask)
            await warm_up(services, loads)
            await sleep(WARM_SECONDS)
            break_time = datetime.now(UTC)
        else:
            break_time = datetime.now(UTC)
            await services[scenario.switch.service].switch(scenario.switch.values)
            await sleep(SWITCH_SECONDS)
        await measure()
        end = datetime.now(UTC)
    finally:  # never leave a live service broken
        if scenario.switch:
            await services[scenario.switch.service].reset()
        if change:
            await wait_for_rollback(telemetry, original, ask)
    return ScenarioRun(None, start, break_time, end)


def services_from_environment(auth) -> dict:
    services = {}
    for name in SERVICES:
        url = os.getenv(f"{name.upper()}_URL", "")
        if url:
            token = os.getenv(f"{name.upper()}_ADMIN_TOKEN", "")
            services[name] = LambdaService(name, url, token, auth)
    return services


async def main(ids: list[str]) -> int:
    if not ids:
        raise SystemExit("name the scenario(s): aws mode never runs everything by accident")
    scenarios = load_scenarios(ids)
    region = os.getenv("AWS_REGION", "")
    if not region:
        raise SystemExit("set AWS_REGION")
    try:
        auth = lab_auth(region)
        services = services_from_environment(auth)
        telemetry = AwsTelemetry(region)  # refuses anything but the investigator role
    except (ValueError, aws_api.WrongRole) as problem:
        raise SystemExit(str(problem)) from None
    for scenario in scenarios:
        reason = why_not_supported(scenario, services)
        if reason:
            raise SystemExit(f"{scenario.id} cannot run in aws mode: {reason}")

    print("This deliberately BREAKS your live services for a few minutes per scenario:")
    for name, service in services.items():
        print(f"  {name}: {service.url}")
    if input("Type yes to continue: ").strip().lower() != "yes":
        raise SystemExit("Stopped. Nothing was sent.")

    failed = 0
    for scenario in scenarios:
        try:
            run = await run_aws_scenario(scenario, services, telemetry)
        except (Stopped, ValueError, RuntimeError) as problem:
            raise SystemExit(f"{scenario.id}: {problem}") from None
        checker = AwsTelemetry(region)
        problems = await check_run(checker, run, scenario)
        failed += bool(problems)
        print(
            f"{'FAIL' if problems else 'ok  '} {scenario.id} "
            f"({checker.removed_line_count} lines hidden)"
        )
        for problem in problems:
            print(f"     {problem}")
        print(
            f"     window: {run.start:%H:%M:%S} to {run.end:%H:%M:%S} UTC, "
            f"broke at {run.break_time:%H:%M:%S}"
        )
    return 1 if failed else 0
