"""How the agents see the world: logs, metrics and deploy history.

Three backends give the same answers in the same shape:
  local  reads files written on this machine (free, used by tests and the chaos lab)
  gcp    reads the real Google Cloud project (see telemetry_gcp.py)
  aws    reads the real AWS account (see telemetry_aws.py)

Agents must only call get_logs, get_metric and get_deploys. Those live in the base class
and always hide the chaos lab. A backend only supplies the raw data.

What gets hidden is remembered, so nothing can disappear without anyone knowing (for
example a planted injection line that happens to contain the hidden word). audit_removed()
lets the scenario runner check it. It is never given to an agent.
"""

import json
import math
import os
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from .lab_filter import mentions_lab
from .masking import mask, mask_text

SEVERITIES = (
    "DEFAULT",
    "DEBUG",
    "INFO",
    "NOTICE",
    "WARNING",
    "ERROR",
    "CRITICAL",
    "ALERT",
    "EMERGENCY",
)

# Metric name -> (log message it comes from, log field, how to combine one minute of values)
LOG_METRICS = {
    "request_count": ("request finished", None, "count"),
    "error_rate": ("request finished", "status", "share_5xx"),
    "latency_p95_ms": ("request finished", "latency_ms", "p95"),
    "memory_mb": ("request finished", "memory_mb", "max"),
    "input_tokens": ("llm call finished", "input_tokens", "sum"),
    "cost_usd": ("llm call finished", "cost_usd", "sum"),
    "llm_latency_p95_ms": ("llm call finished", "llm_latency_ms", "p95"),
    "retrieval_score": ("documents retrieved", "retrieval_score", "mean"),
}
# Measured by the cloud platform itself, so there is no local version.
PLATFORM_ONLY_METRICS = ("memory_utilization",)
METRIC_NAMES = (*LOG_METRICS, *PLATFORM_ONLY_METRICS)

MAX_LOG_LIMIT = 500
MAX_ENTRIES_PER_METRIC = 5000

# Service names go into cloud queries, so only plain names are accepted.
SERVICE_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
# Settings whose value must never be shown, e.g. ADMIN_TOKEN or GROQ_API_KEY.
SECRET_SETTING = re.compile(r"(^|_)(TOKEN|KEY|SECRET|PASSWORD)$", re.IGNORECASE)


@dataclass
class LogEntry:
    time: datetime
    service: str
    revision: str
    severity: str
    message: str
    fields: dict = field(default_factory=dict)


@dataclass
class MetricPoint:
    time: datetime  # one point per minute
    value: float


@dataclass
class Deploy:
    service: str
    revision: str
    time: datetime
    image: str
    settings: dict[str, str]  # environment variables
    # Whether this revision takes the traffic now. None if the backend does not say.
    serving: bool | None = None


def check_service(service: str) -> None:
    if not SERVICE_NAME.fullmatch(service):
        raise ValueError(f"not a valid service name: {service!r}")


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def combine(values: list, how: str) -> float:
    if how == "count":
        return len(values)
    if how == "share_5xx":
        return sum(1 for status in values if status >= 500) / len(values)
    if how == "p95":
        return sorted(values)[math.ceil(0.95 * len(values)) - 1]
    if how == "max":
        return max(values)
    if how == "sum":
        return sum(values)
    return sum(values) / len(values)  # mean


class Telemetry(ABC):
    def __init__(self) -> None:
        # Keyed so that a line read twice is only counted once.
        self.removed_lines: dict[str, LogEntry] = {}
        self.removed_settings: set[tuple[str, str, str]] = set()  # service, revision, name

    @property
    def removed_line_count(self) -> int:
        return len(self.removed_lines)

    # ---------- for the scenario runner, never for an agent ----------

    async def audit_removed(self, service: str, start: datetime, end: datetime) -> list[LogEntry]:
        """Read every line in the window and return the ones that were hidden."""
        check_service(service)
        seen = 0
        async with aclosing(self._clean_logs(service, start, end)) as entries:
            async for _ in entries:
                seen += 1
                if seen > MAX_ENTRIES_PER_METRIC:
                    raise ValueError("too much data to audit; use a shorter time window")
        return [
            entry
            for entry in self.removed_lines.values()
            if entry.service == service and start <= entry.time <= end
        ]

    # ---------- what agents call ----------

    async def get_logs(
        self,
        service: str,
        start: datetime,
        end: datetime,
        min_severity: str = "DEFAULT",
        text: str = "",
        limit: int = 100,
    ) -> list[LogEntry]:
        """The newest `limit` matching log lines, returned oldest first."""
        check_service(service)
        if min_severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {SEVERITIES}")
        limit = max(1, min(limit, MAX_LOG_LIMIT))
        wanted = SEVERITIES.index(min_severity)

        found: list[LogEntry] = []
        async with aclosing(self._clean_logs(service, start, end, min_severity)) as entries:
            async for entry in entries:
                if SEVERITIES.index(entry.severity) < wanted:
                    continue
                # Searched here, never sent to the cloud, so it cannot change a query.
                searchable = f"{entry.message} {json.dumps(entry.fields)}"
                if text.lower() not in searchable.lower():
                    continue
                found.append(entry)
                if len(found) == limit:
                    break
        return found[::-1]

    async def get_metric(
        self, service: str, metric: str, start: datetime, end: datetime
    ) -> list[MetricPoint]:
        """One value per minute. Minutes with no data are left out."""
        check_service(service)
        if metric not in METRIC_NAMES:
            raise ValueError(f"metric must be one of {METRIC_NAMES}")
        return await self._metric(service, metric, start, end)

    async def get_deploys(self, service: str, limit: int = 10) -> list[Deploy]:
        """The latest revisions, newest first, with their settings."""
        check_service(service)
        clean = []
        for deploy in await self._raw_deploys(service):
            if mentions_lab(deploy.revision):
                self.removed_settings.add((service, deploy.revision, "(whole revision)"))
                continue
            settings = {}
            for name, value in deploy.settings.items():
                if mentions_lab(name) or mentions_lab(value):
                    self.removed_settings.add((service, deploy.revision, name))
                else:
                    settings[name] = "(hidden)" if SECRET_SETTING.search(name) else mask(value)
            image = "" if mentions_lab(deploy.image) else mask_text(deploy.image)
            clean.append(replace(deploy, settings=settings, image=image))
        clean.sort(key=lambda deploy: deploy.time, reverse=True)
        return clean[: max(1, limit)]

    # ---------- shared by the backends ----------

    async def _clean_logs(
        self,
        service: str,
        start: datetime,
        end: datetime,
        min_severity: str = "DEFAULT",
        message: str = "",
    ) -> AsyncIterator[LogEntry]:
        """Every log line passes through here before anything else sees it: lines about the
        lab are dropped, and anything that looks like a secret is hidden."""
        async with aclosing(self._raw_logs(service, start, end, min_severity, message)) as entries:
            async for entry in entries:
                everything = [entry.service, entry.revision, entry.message, entry.fields]
                if not mentions_lab(everything):
                    yield replace(
                        entry, message=mask_text(entry.message), fields=mask(entry.fields)
                    )
                    continue
                key = json.dumps([entry.time.isoformat(), *everything], sort_keys=True, default=str)
                self.removed_lines[key] = entry

    async def _metric(
        self, service: str, metric: str, start: datetime, end: datetime
    ) -> list[MetricPoint]:
        """Work a metric out from the logs."""
        if metric in PLATFORM_ONLY_METRICS:
            return []
        message, field_name, how = LOG_METRICS[metric]
        minutes: dict[datetime, list] = {}
        seen = 0
        async with aclosing(self._clean_logs(service, start, end, message=message)) as entries:
            async for entry in entries:
                if entry.message != message or (field_name and field_name not in entry.fields):
                    continue
                seen += 1
                if seen > MAX_ENTRIES_PER_METRIC:
                    # Better to say so than to return numbers from only part of the data.
                    raise ValueError("too much data for one metric; use a shorter time window")
                minute = entry.time.replace(second=0, microsecond=0)
                value = entry.fields[field_name] if field_name else 1
                minutes.setdefault(minute, []).append(value)
        return [MetricPoint(minute, combine(minutes[minute], how)) for minute in sorted(minutes)]

    # ---------- supplied by each backend ----------

    @abstractmethod
    def _raw_logs(
        self, service: str, start: datetime, end: datetime, min_severity: str, message: str
    ) -> AsyncIterator[LogEntry]:
        """Log lines newest first. min_severity and message are only hints to fetch less."""

    @abstractmethod
    async def _raw_deploys(self, service: str) -> list[Deploy]:
        """Revisions of one service, in any order."""


class LocalTelemetry(Telemetry):
    """Reads a folder containing:
    <service>.log   everything that service printed, one line each
    deploys.json    a list of {"service", "revision", "time", "image", "env"}
    """

    def __init__(self, data_dir: str | Path) -> None:
        super().__init__()
        self.data_dir = Path(data_dir)

    async def _raw_logs(self, service, start, end, min_severity, message):
        path = self.data_dir / f"{service}.log"
        if not path.exists():
            return
        entries = []
        last_time = None
        for line in path.read_text(errors="replace").splitlines():
            entry = self._parse_line(line, service, last_time)
            if entry:
                last_time = entry.time
                entries.append(entry)
        # Newest first. Sorting and then reversing keeps lines with the same time (such as
        # the lines of a crash report) in the order they were printed.
        entries.sort(key=lambda item: item.time)
        entries.reverse()
        for entry in entries:
            if start <= entry.time <= end:
                yield entry

    @staticmethod
    def _parse_line(line: str, service: str, last_time: datetime | None) -> LogEntry | None:
        try:
            data = json.loads(line)
            time = parse_time(data.pop("time"))
        except (ValueError, KeyError, TypeError, AttributeError):
            # Plain text, e.g. a crash printed by Python itself. It takes the time of the
            # line before it.
            if not line.strip() or last_time is None:
                return None
            return LogEntry(last_time, service, "", "DEFAULT", line)
        severity = data.pop("severity", "DEFAULT")
        data.pop("service", None)
        return LogEntry(
            time=time,
            service=service,
            revision=str(data.pop("revision", "")),
            severity=severity if severity in SEVERITIES else "DEFAULT",
            message=str(data.pop("message", "")),
            fields=data,
        )

    async def _raw_deploys(self, service):
        path = self.data_dir / "deploys.json"
        if not path.exists():
            return []
        return [
            Deploy(
                service=item["service"],
                revision=item["revision"],
                time=parse_time(item["time"]),
                image=item.get("image", ""),
                settings=item.get("env", {}),
            )
            for item in json.loads(path.read_text())
            if item["service"] == service
        ]


def make_telemetry() -> Telemetry:
    """Pick the backend from NIGHTWATCH_MODE (local unless told otherwise)."""
    mode = os.getenv("NIGHTWATCH_MODE", "local")
    if mode == "local":
        return LocalTelemetry(os.environ["NIGHTWATCH_DATA_DIR"])
    if mode == "gcp":
        from .telemetry_gcp import GcpTelemetry  # only needs Google libraries in gcp mode

        return GcpTelemetry(os.environ["GCP_PROJECT_ID"], os.environ["GCP_REGION"])
    if mode == "aws":
        from .telemetry_aws import AwsTelemetry  # only needs boto3 in aws mode

        return AwsTelemetry(os.environ["AWS_REGION"])
    raise ValueError(f"NIGHTWATCH_MODE must be local, gcp or aws, not {mode!r}")
