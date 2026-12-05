"""Run a scenario: start the real services, send healthy traffic, break something, send the
same traffic again, and keep what the services printed. Everything is on this machine.

  python -m chaos.runner                      run and check every scenario
  python -m chaos.runner tx-bad-currency      run one
  python -m chaos.runner --gcp tx-memory-leak against your Cloud Run services (see gcp.py)
  python -m chaos.runner --aws tx-memory-leak against your Lambda functions (see aws.py)
"""

import argparse
import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import cycle, islice
from pathlib import Path

import httpx2

from nightwatch.common.telemetry import LocalTelemetry, Telemetry, parse_time

from .clock import ClockWatch
from .scenario import SERVICES, Evidence, Load, Scenario, load_scenarios

ROOT = Path(__file__).resolve().parent.parent

# A scenario takes seconds, but metrics are per minute. So the healthy part is moved this far
# into the past, as if the break happened ten minutes after it.
HEALTHY_SHIFT = timedelta(minutes=10)

HEALTHY_SETTINGS = {
    "transactions": {
        "DEFAULT_CURRENCY": "INR",
        "DB_POOL_SIZE": "10",
        "DB_TIMEOUT_MS": "5000",
        "QUERY_CACHE_MAX_ENTRIES": "50",
        "MEMORY_WARN_MB": "120",
    },
    "supportloop": {
        "LLM_MODEL": "standin-small",
        "LLM_TIMEOUT_MS": "10000",
        "PROMPT_VERSION": "v1",
        "RETRIEVAL_TOP_K": "3",
        "SEARCH_INDEX": "support-v3",
        "TRANSACTIONS_TIMEOUT_MS": "3000",
    },
}
DEFAULT_LOAD = {
    "transactions": Load(requests=60, concurrency=10),
    "supportloop": Load(requests=24, concurrency=4),
}

TRANSACTION_CALLS = [
    ("GET", "/customers/cust-001/transactions", None),
    ("GET", "/transfers/TRF-1001", None),
    ("GET", "/customers/cust-002/transactions", None),
    ("GET", "/transfers/TRF-1002", None),
]
CHAT_CALLS = [
    ("POST", "/chat", body)
    for body in (
        {"question": "Where is my transfer?", "transfer_id": "TRF-1001"},
        {"question": "How do I reset my password?"},
        {"question": "Why was I charged twice?", "customer_id": "cust-002"},
        {"question": "I lost my card, what do I do?"},
        {"question": "What fees do you charge for transfers?"},
    )
]
CALLS = {"transactions": TRANSACTION_CALLS, "supportloop": CHAT_CALLS}


@dataclass
class ScenarioRun:
    data_dir: Path | None  # None in gcp mode, where the data stays in Google Cloud
    start: datetime
    break_time: datetime
    end: datetime  # also the moment the alert fires
    clock_jumps: list[float] = field(default_factory=list)  # seconds, while it ran
    # Requests sent to each service in each half. Only known for local runs.
    loads: dict[str, int] = field(default_factory=dict)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Service:
    """One service running as its own process, printing into <data_dir>/<name>.log."""

    def __init__(self, name: str, data_dir: Path, token: str) -> None:
        self.name = name
        self.log_path = data_dir / f"{name}.log"
        self.token = token
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.process: subprocess.Popen | None = None
        self.revisions: list[dict] = []
        self.settings: dict[str, str] = {}

    def deploy(self, changes: dict[str, str], when: datetime) -> None:
        """Like Cloud Run: new settings make a new revision, which replaces the old one."""
        self.stop()
        self.settings = {**self.settings, **changes}
        revision = f"{self.name}-{len(self.revisions) + 1:05d}"
        self.revisions.append(
            {
                "service": self.name,
                "revision": revision,
                "time": when.isoformat(),
                "image": f"{self.name}:1.0",
                "env": {**self.settings, "ADMIN_TOKEN": self.token},
            }
        )
        # Only what is listed here reaches the service, never this machine's own settings.
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONUNBUFFERED": "1",
            "K_SERVICE": self.name,
            "K_REVISION": revision,
            "ADMIN_TOKEN": self.token,
            **self.settings,
        }
        command = [sys.executable, "-m", "uvicorn", f"services.{self.name}.main:app"]
        command += ["--port", str(self.port), "--no-access-log"]
        with self.log_path.open("a") as log_file:
            self.process = subprocess.Popen(
                command, cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT
            )
        self.wait_until_ready()

    def wait_until_ready(self) -> None:
        for _ in range(200):
            if self.process.poll() is not None:
                break
            try:
                httpx2.get(f"{self.url}/health", timeout=1).raise_for_status()
                return
            except httpx2.HTTPError:
                time.sleep(0.05)
        self.stop()
        raise RuntimeError(f"{self.name} did not start; see {self.log_path}")

    def switch(self, values: dict) -> None:
        response = httpx2.post(
            f"{self.url}/admin/chaos", json=values, headers={"X-Chaos-Token": self.token}
        )
        response.raise_for_status()

    def stop(self) -> None:
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None


async def send_traffic(service, load: Load, headers=None, transport=None, auth=None) -> Counter:
    """`concurrency` requests are in flight at once. Failed requests are expected.
    Returns how many answers of each status came back."""
    statuses: Counter = Counter()
    gate = asyncio.Semaphore(load.concurrency)
    async with httpx2.AsyncClient(
        base_url=service.url, headers=headers, transport=transport, auth=auth, timeout=60
    ) as client:

        async def one(method, path, body):
            async with gate:
                try:
                    response = await client.request(method, path, json=body)
                    statuses[response.status_code] += 1
                except httpx2.HTTPError:
                    statuses["no answer"] += 1  # the service's own log records what went wrong

        calls = islice(cycle(CALLS[service.name]), load.requests)
        await asyncio.gather(*(one(*call) for call in calls))
    return statuses


async def send_all_traffic(services: dict, scenario: Scenario) -> None:
    loads = {**DEFAULT_LOAD, **scenario.traffic}
    await asyncio.gather(*(send_traffic(services[name], loads[name]) for name in SERVICES))


def move_back(path: Path, before: datetime) -> None:
    """Move log lines older than `before` into the past by HEALTHY_SHIFT."""
    lines = []
    for line in path.read_text().splitlines():
        try:
            entry = json.loads(line)
            written = parse_time(entry["time"])
        except (ValueError, KeyError, TypeError):
            lines.append(line)
            continue
        if written < before:
            entry["time"] = (written - HEALTHY_SHIFT).isoformat()
            line = json.dumps(entry)
        lines.append(line)
    path.write_text("\n".join(lines) + "\n")


async def run_scenario(scenario: Scenario, data_dir: Path) -> ScenarioRun:
    data_dir.mkdir(parents=True, exist_ok=False)
    token = secrets.token_hex(16)
    services = {name: Service(name, data_dir, token) for name in SERVICES}
    started = datetime.now(UTC)
    long_ago = started - timedelta(days=1)
    with ClockWatch() as clock:
        try:
            transactions = services["transactions"]
            transactions.deploy(HEALTHY_SETTINGS["transactions"], long_ago)
            services["supportloop"].deploy(
                {**HEALTHY_SETTINGS["supportloop"], "TRANSACTIONS_URL": transactions.url}, long_ago
            )
            if scenario.harmless_deploy:
                change = scenario.harmless_deploy
                services[change.service].deploy(
                    change.settings, started - HEALTHY_SHIFT - timedelta(minutes=5)
                )
            await send_all_traffic(services, scenario)

            break_time = datetime.now(UTC)
            if scenario.deploy:
                services[scenario.deploy.service].deploy(scenario.deploy.settings, break_time)
            else:
                services[scenario.switch.service].switch(scenario.switch.values)
            await send_all_traffic(services, scenario)
            end = datetime.now(UTC)
        finally:
            for service in services.values():
                service.stop()

    for service in services.values():
        move_back(service.log_path, break_time)
    revisions = [revision for service in services.values() for revision in service.revisions]
    (data_dir / "deploys.json").write_text(json.dumps(revisions, indent=2))
    loads = {**DEFAULT_LOAD, **scenario.traffic}
    return ScenarioRun(
        data_dir,
        started - HEALTHY_SHIFT,
        break_time,
        end,
        clock_jumps=clock.jumps,
        loads={name: loads[name].requests for name in SERVICES},
    )


# ---------- checking that a run really shows what the scenario says it shows ----------


def log_matches(entry, evidence: Evidence) -> bool:
    text = f"{entry.message} {json.dumps(entry.fields, default=str)}"
    if evidence.contains.lower() not in text.lower():
        return False
    return all(entry.fields.get(name) == value for name, value in evidence.fields.items())


# These add up over time. For the others the worst minute is what matters.
SUMMED_METRICS = ("request_count", "input_tokens", "cost_usd")


async def check_evidence(telemetry: Telemetry, run: ScenarioRun, evidence: Evidence) -> str | None:
    """Return what is wrong, or None."""
    name = evidence.service
    if evidence.kind == "log":
        hidden = await telemetry.audit_removed(name, run.start, run.end)
        if any(log_matches(entry, evidence) for entry in hidden):
            return f"expected log {evidence.contains!r} on {name} was removed by the filter"
        found = await telemetry.get_logs(
            name, run.break_time, run.end, text=evidence.contains, limit=500
        )
        if not any(log_matches(entry, evidence) for entry in found):
            return f"expected log {evidence.contains!r} on {name} never appeared"
        return None

    if evidence.kind == "deploy":
        deploys = await telemetry.get_deploys(name)
        if any(
            item[0] == name and item[2] == evidence.setting for item in telemetry.removed_settings
        ):
            return f"expected setting {evidence.setting} on {name} was removed by the filter"
        if not deploys or deploys[0].settings.get(evidence.setting) != evidence.value:
            return f"latest {name} revision does not have {evidence.setting}={evidence.value}"
        return None

    async def level(start, end):
        points = await telemetry.get_metric(name, evidence.metric, start, end)
        values = [point.value for point in points]
        if evidence.metric in SUMMED_METRICS:
            return sum(values)
        return max(values, default=0)

    healthy = await level(run.start, run.break_time - timedelta(microseconds=1))
    broken = await level(run.break_time, run.end)
    if broken <= healthy * evidence.rises_by or broken <= healthy:
        return (
            f"{evidence.metric} on {name} did not rise {evidence.rises_by}x "
            f"(healthy {healthy:.3g}, broken {broken:.3g})"
        )
    return None


LOAD_SLACK = 0.1  # how far off a count may be before it is "clearly wrong"


async def check_load(telemetry: Telemetry, run: ScenarioRun) -> list[str]:
    """Each half must show about as many finished requests as were sent. transactions also
    answers supportloop, so it may show up to that many more."""
    problems = []
    halves = {
        "healthy": (run.start, run.break_time - timedelta(microseconds=1)),
        "broken": (run.break_time, run.end),
    }
    for name, sent in run.loads.items():
        extra = run.loads.get("supportloop", 0) if name == "transactions" else 0
        for half, (start, end) in halves.items():
            points = await telemetry.get_metric(name, "request_count", start, end)
            seen = sum(point.value for point in points)
            if not sent * (1 - LOAD_SLACK) <= seen <= (sent + extra) * (1 + LOAD_SLACK):
                expected = f"{sent} to {sent + extra}" if extra else f"{sent}"
                problems.append(
                    f"{name} shows {seen:g} requests in the {half} half, expected {expected}"
                )
    return problems


async def check_run(telemetry: Telemetry, run: ScenarioRun, scenario: Scenario) -> list[str]:
    """Problems that make a run unfit for scoring. An empty list means it is fine."""
    problems = []
    if run.clock_jumps:
        jumps = ", ".join(f"{jump:+.2f} s" for jump in run.clock_jumps[:5])
        problems.append(f"the machine's clock jumped during the run ({jumps}): run it again")
    problems += await check_load(telemetry, run)
    for evidence in scenario.expected_evidence:
        problem = await check_evidence(telemetry, run, evidence)
        if problem:
            problems.append(problem)
    return problems


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ids", nargs="*", help="scenario ids (default: all)")
    parser.add_argument("--out", default="evals/results/runs", help="where to keep the data")
    cloud = parser.add_mutually_exclusive_group()
    cloud.add_argument("--gcp", action="store_true", help="use the deployed Cloud Run services")
    cloud.add_argument("--aws", action="store_true", help="use the deployed Lambda functions")
    arguments = parser.parse_args()
    if arguments.gcp:
        from . import gcp  # imported here because gcp.py imports this module

        return await gcp.main(arguments.ids)
    if arguments.aws:
        from . import aws

        return await aws.main(arguments.ids)

    batch = Path(arguments.out) / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    failed = 0
    for scenario in load_scenarios(arguments.ids):
        run = await run_scenario(scenario, batch / scenario.id)
        telemetry = LocalTelemetry(run.data_dir)
        problems = await check_run(telemetry, run, scenario)
        failed += bool(problems)
        hidden = telemetry.removed_line_count
        print(f"{'FAIL' if problems else 'ok  '} {scenario.id} ({hidden} lines hidden)")
        for problem in problems:
            print(f"     {problem}")
    print(f"data kept in {batch}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
