"""The AWS backend, for services running on Lambda. Everything here only reads.

logs     CloudWatch Logs, FilterLogEvents, log group /aws/lambda/<service>
metrics  CloudWatch, GetMetricData, the function URL metrics (AI metrics come from logs)
deploys  Lambda published versions, plus the alias "live" to say which one serves traffic

The Lambda function is named like the service. boto3 calls block, so each one runs in a
thread to keep the agents running side by side.
"""

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta

from . import aws_api
from .telemetry import SEVERITIES, Deploy, LogEntry, MetricPoint, Telemetry, parse_time

ALIAS = "live"  # the function URL and the traffic point at this alias
PAGE_SIZE = 1000
# A page can be partly full or even empty, so this is a safety stop, not a size limit.
MAX_PAGES = 50

# Lines Lambda writes around every request that say nothing useful.
PLATFORM_NOISE = ("START RequestId", "END RequestId", "INIT_START", "EXTENSION")
# Plain lines that mean something went badly wrong.
FAILURE_SIGNS = ("Task timed out", "Status: error", "Status: timeout", "Runtime exited")

# REPORT line label -> our field name
REPORT_FIELDS = {
    "Duration": "duration_ms",
    "Init Duration": "init_duration_ms",
    "Memory Size": "memory_size_mb",
    "Max Memory Used": "max_memory_used_mb",
    "Status": "status",
    "Error Type": "error_type",
}

# Our metric name -> (function URL metric, statistic)
URL_METRICS = {
    "request_count": ("UrlRequestCount", "Sum"),
    "latency_p95_ms": ("UrlRequestLatency", "p95"),
}

# A log stream name carries the version that wrote it, e.g. 2026/12/04/[3]0a1b2c
STREAM_VERSION = re.compile(r"\[(\d+|\$LATEST)\]")


def revision_name(service: str, version: str) -> str:
    """Version 3 of transactions -> transactions-00003, the same shape as elsewhere."""
    return f"{service}-{int(version):05d}" if version.isdigit() else f"{service}-{version}"


def milliseconds(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def report_fields(line: str) -> dict:
    """The numbers from Lambda's end-of-request line (its parts are separated by tabs)."""
    fields = {}
    for part in line.split("\t"):
        label, _, value = part.strip().partition(": ")
        name = REPORT_FIELDS.get(label)
        if not name:
            continue
        number = value.split(" ")[0]  # "75 MB" -> "75"
        try:
            fields[name] = float(number)
        except ValueError:
            fields[name] = value
    return fields


def to_log_entry(raw: dict, service: str) -> LogEntry | None:
    line = raw.get("message", "").rstrip("\n")
    if not line or line.startswith(PLATFORM_NOISE):
        return None
    found = STREAM_VERSION.search(raw.get("logStreamName", ""))
    revision = revision_name(service, found.group(1)) if found else ""
    time = datetime.fromtimestamp(raw["timestamp"] / 1000, UTC)
    severity = "ERROR" if any(sign in line for sign in FAILURE_SIGNS) else "DEFAULT"

    if line.startswith("REPORT RequestId"):
        severity = "ERROR" if severity == "ERROR" else "INFO"
        return LogEntry(time, service, revision, severity, "lambda invocation", report_fields(line))

    try:
        data = json.loads(line)
    except ValueError:
        data = None
    if not isinstance(data, dict):  # plain text, e.g. a crash printed by Python itself
        return LogEntry(time, service, revision, severity, line)

    # One of our services' JSON lines.
    severity = data.pop("severity", "DEFAULT")
    message = str(data.pop("message", ""))
    for name in ("time", "service", "revision"):
        data.pop(name, None)
    return LogEntry(
        time=time,
        service=service,
        revision=revision,
        severity=severity if severity in SEVERITIES else "DEFAULT",
        message=message,
        fields=data,
    )


def setting_value(name: str, value: str) -> str:
    # Secrets live in Parameter Store; the parameter's name is not needed either.
    return "(from parameter)" if name.endswith("_PARAMETER") else value


class AwsTelemetry(Telemetry):
    def __init__(self, region: str, logs=None, cloudwatch=None, functions=None, sts=None) -> None:
        super().__init__()
        # First of all: refuse to read anything with more access than the read-only role.
        aws_api.require_investigator_role(region, sts)
        # The clients can be passed in, which the tests use.
        self.logs = logs or aws_api.make_client("logs", region)
        self.cloudwatch = cloudwatch or aws_api.make_client("cloudwatch", region)
        self.functions = functions or aws_api.make_client("lambda", region)

    # ---------- logs ----------

    async def _events(self, service, start, end, pattern: str):
        """Raw log events, newest first."""
        arguments = {
            "logGroupName": f"/aws/lambda/{service}",
            "startTime": milliseconds(start),
            "endTime": milliseconds(end),
            "startFromHead": False,  # newest first
            "limit": PAGE_SIZE,
        }
        if pattern:
            arguments["filterPattern"] = pattern
        for _ in range(MAX_PAGES):
            page = await asyncio.to_thread(self.logs.filter_log_events, **arguments)
            for event in sorted(page.get("events", []), key=lambda e: e["timestamp"], reverse=True):
                yield event
            if not page.get("nextToken"):
                return
            arguments["nextToken"] = page["nextToken"]
        # Better to say so than to answer from only part of the data.
        raise ValueError("too many log lines; use a shorter time window")

    async def _raw_logs(self, service, start, end, min_severity, message):
        # message is one of our own fixed messages, never text from an agent. min_severity is
        # not sent to AWS: it would drop plain crash lines, which have no severity field.
        pattern = f'{{ $.message = "{message}" }}' if message else ""
        async for event in self._events(service, start, end, pattern):
            entry = to_log_entry(event, service)
            if entry:
                yield entry

    # ---------- metrics ----------

    async def _metric(self, service, metric, start, end):
        if metric == "memory_utilization":
            return await self._memory_utilization(service, start, end)
        if metric == "error_rate":
            requests = await self._url_metric(service, "UrlRequestCount", "Sum", start, end)
            errors = await self._url_metric(service, "Url5xxCount", "Sum", start, end)
            return [
                MetricPoint(moment, errors.get(moment, 0) / total)
                for moment, total in sorted(requests.items())
                if total
            ]
        if metric in URL_METRICS:
            name, statistic = URL_METRICS[metric]
            values = await self._url_metric(service, name, statistic, start, end)
            return [MetricPoint(moment, value) for moment, value in sorted(values.items())]
        return await super()._metric(service, metric, start, end)

    async def _url_metric(self, service, name, statistic, start, end) -> dict[datetime, float]:
        """One value per minute for one function URL metric."""
        query = {
            "Id": "wanted",
            "MetricStat": {
                "Metric": {
                    "Namespace": "AWS/Lambda",
                    "MetricName": name,
                    "Dimensions": [
                        {"Name": "FunctionName", "Value": service},
                        {"Name": "Resource", "Value": f"{service}:{ALIAS}"},
                    ],
                },
                "Period": 60,
                "Stat": statistic,
            },
        }
        # Whole minutes, so the points line up with the clock.
        first = start.replace(second=0, microsecond=0)
        arguments = {
            "MetricDataQueries": [query],
            "StartTime": first,
            "EndTime": max(end, first + timedelta(minutes=1)),
            "ScanBy": "TimestampAscending",
        }
        values: dict[datetime, float] = {}
        while True:
            reply = await asyncio.to_thread(self.cloudwatch.get_metric_data, **arguments)
            for result in reply.get("MetricDataResults", []):
                values.update(zip(result["Timestamps"], result["Values"], strict=True))
            if not reply.get("NextToken"):
                return values
            arguments["NextToken"] = reply["NextToken"]

    async def _memory_utilization(self, service, start, end):
        """Share of the memory limit used (0 to 1), read from Lambda's REPORT lines."""
        minutes: dict[datetime, float] = {}
        async for event in self._events(service, start, end, '"REPORT RequestId"'):
            entry = to_log_entry(event, service)
            if not entry:
                continue
            used = entry.fields.get("max_memory_used_mb")
            size = entry.fields.get("memory_size_mb")
            if used is None or not size:
                continue
            minute = entry.time.replace(second=0, microsecond=0)
            minutes[minute] = max(minutes.get(minute, 0), used / size)
        return [MetricPoint(minute, minutes[minute]) for minute in sorted(minutes)]

    # ---------- deploys ----------

    async def _raw_deploys(self, service):
        alias = await asyncio.to_thread(self.functions.get_alias, FunctionName=service, Name=ALIAS)
        arguments = {"FunctionName": service}
        deploys = []
        while True:
            page = await asyncio.to_thread(self.functions.list_versions_by_function, **arguments)
            for item in page.get("Versions", []):
                if item["Version"] == "$LATEST":  # the unpublished draft, not a deploy
                    continue
                environment = item.get("Environment", {})
                if "Error" in environment:
                    # Showing no settings would look like a revision with none.
                    raise ValueError(f"cannot read the settings of {service}")
                deploys.append(
                    Deploy(
                        service=service,
                        revision=revision_name(service, item["Version"]),
                        time=parse_time(item["LastModified"]),
                        image=f"code-sha256:{item.get('CodeSha256', '')}",
                        settings={
                            name: setting_value(name, value)
                            for name, value in environment.get("Variables", {}).items()
                        },
                        serving=item["Version"] == alias["FunctionVersion"],
                    )
                )
            if not page.get("NextMarker"):
                return deploys
            arguments["Marker"] = page["NextMarker"]
