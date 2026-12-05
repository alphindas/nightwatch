"""Carry out one fix that a person has approved.

  export AWS_PROFILE=nightwatch-remediator
  python -m nightwatch.remediate transactions list
  python -m nightwatch.remediate transactions rollback --expect-revision transactions-00001
  python -m nightwatch.remediate transactions scale_up

It shows exactly what will change, asks for "yes", calls the remediation MCP server, then
checks /health. It refuses unless the AWS role is nightwatch-remediator.
"""

import argparse
import asyncio
import json
import os
import sys
import urllib.error
import urllib.request

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError
from mcp import Client, StdioServerParameters, stdio_client

from nightwatch.common import aws_api
from nightwatch.common.telemetry_aws import ALIAS
from nightwatch.remediation_mcp.actions import (
    ALLOWED,
    REMEDIATOR_ROLE,
    Refused,
    next_memory,
    previous_version,
)

ACTIONS = ("list", "rollback", "scale_up")


async def call(client: Client, tool: str, **arguments) -> dict:
    result = await client.call_tool(tool, arguments)
    text = "".join(getattr(part, "text", "") for part in result.content)
    if result.is_error:
        raise Refused(text[:500])
    return json.loads(text)


def describe(version: dict) -> str:
    return f"version {version['version']} ({version['revision']}, {version['memory_mb']} MB)"


def plan(action: str, listing: dict, expect_revision: str = "") -> tuple[str, dict, list]:
    """(tool, its arguments, lines saying exactly what will change). Changes nothing."""
    service, live = listing["service"], listing["live"]
    by_number = {v["version"]: v for v in listing["versions"]}
    if live not in by_number:
        raise Refused(f'cannot see the version "{ALIAS}" points at')
    now = by_number[live]
    if action == "scale_up":
        memory = next_memory(now["memory_mb"])
        lines = [
            f"{service}: publish a new version equal to {describe(now)}",
            f"memory: {now['memory_mb']} MB -> {memory} MB (this raises the cost per request)",
            f'then move the alias "{ALIAS}" to the new version',
        ]
        return "scale_up", {"service": service, "from_version": live, "to_memory_mb": memory}, lines
    target = by_number[previous_version(list(by_number), live)]
    if expect_revision and target["revision"] != expect_revision:
        raise Refused(
            f"the report asked for {expect_revision}, but the version before the live one is "
            f"{target['revision']}. Nothing was changed. Run the list action and decide by hand."
        )
    lines = [f'{service}: move the alias "{ALIAS}" from {describe(now)} to {describe(target)}']
    if now["code_sha256"] != target["code_sha256"]:
        lines.append("code: the two versions have DIFFERENT images")
    for name in sorted({*now["settings"], *target["settings"]}):
        before, after = now["settings"].get(name), target["settings"].get(name)
        if before != after:
            lines.append(f"setting {name}: {before!r} -> {after!r}")
    arguments = {"service": service, "from_version": live, "to_version": target["version"]}
    return "rollback_to_previous", arguments, lines


async def run(client: Client, service, action, expect_revision="", health=None, ask=input) -> int:
    # Caught here: an error leaving the client's block would arrive wrapped in a group.
    try:
        return await carry_out(client, service, action, expect_revision, health, ask)
    except (Refused, BotoCoreError, ClientError) as problem:
        print(f"Refused: {problem}")
        return 1


async def carry_out(client: Client, service, action, expect_revision, health, ask) -> int:
    listing = await call(client, "list_versions", service=service)
    if action == "list":
        for version in listing["versions"]:
            mark = "  <- live" if version["version"] == listing["live"] else ""
            print(describe(version) + mark)
        return 0
    tool, arguments, lines = plan(action, listing, expect_revision)
    before = health(service)
    print("This will change your live service:")
    print("\n".join(f"  {line}" for line in lines))
    print(f"/health now: {before}")
    if ask('Type "yes" to do it: ').strip() != "yes":
        print("Stopped. Nothing was changed.")
        return 1
    done = await call(client, tool, **arguments)
    after = health(service)
    print(f"live version: {done['live_before']} -> {done['live_after']}")
    if "memory_mb_after" in done:
        print(f"memory: {done['memory_mb_before']} MB -> {done['memory_mb_after']} MB")
    print(f"/health: {before} -> {after}")
    print("/health only shows that the app answers. Send a real request to see it is fixed.")
    return 0 if after.startswith("200") else 1


def health_checker(region: str, functions=None, session=None, opener=urllib.request.urlopen):
    """A signed GET of /health through the function URL on the alias."""
    session = session or boto3.session.Session(region_name=region)
    functions = functions or session.client("lambda")

    def health(service: str) -> str:
        try:
            config = functions.get_function_url_config(FunctionName=service, Qualifier=ALIAS)
            request = AWSRequest(method="GET", url=config["FunctionUrl"].rstrip("/") + "/health")
            credentials = session.get_credentials().get_frozen_credentials()
            SigV4Auth(credentials, "lambda", region).add_auth(request)
            signed = urllib.request.Request(request.url, headers=dict(request.headers))
            with opener(signed, timeout=60) as response:
                return f"{response.status} ok"
        except urllib.error.HTTPError as problem:
            return f"{problem.code} error"
        except (urllib.error.URLError, TimeoutError, BotoCoreError, ClientError) as problem:
            return f"no answer ({type(problem).__name__})"

    return health


async def main(argv=None, sts=None) -> int:
    parser = argparse.ArgumentParser(description="Carry out one approved fix.")
    parser.add_argument("service", choices=ALLOWED)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument(
        "--expect-revision", default="", help="rollback only if it goes to this revision"
    )
    arguments = parser.parse_args(argv)
    try:
        region = os.getenv("AWS_REGION") or boto3.session.Session().region_name
        if not region:
            raise Refused("set AWS_REGION")
        aws_api.require_role(region, REMEDIATOR_ROLE, sts)
        # The server inherits this environment, so it logs in as the same role.
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "nightwatch.remediation_mcp.server"],
            env={**os.environ, "AWS_REGION": region},
        )
        async with Client(stdio_client(server)) as client:
            return await run(
                client,
                arguments.service,
                arguments.action,
                arguments.expect_revision,
                health_checker(region),
            )
    except (Refused, aws_api.WrongRole, BotoCoreError, ClientError) as problem:
        print(f"Refused: {problem}")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
