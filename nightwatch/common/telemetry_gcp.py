"""The real Google Cloud backend. Everything here only reads.

logs     Cloud Logging MCP server, tool list_log_entries
metrics  Cloud Monitoring MCP server, tool list_timeseries (AI metrics come from logs)
deploys  Cloud Run Admin API: the Cloud Run MCP server cannot list revisions
"""

import asyncio
import random
from datetime import UTC, datetime

from . import google_api
from .telemetry import SEVERITIES, Deploy, LogEntry, MetricPoint, Telemetry, parse_time

PAGE_SIZE = 500
MAX_PAGES = 11  # enough for the metric limit of 5000 entries
# Cloud Logging allows 60 reads a minute per project. When it says "slow down", wait this long
# and try again. The waits add up to just over a minute, then we give up.
RETRY_WAITS_SECONDS = (2, 5, 10, 20, 30)

# Metric name -> (Cloud Run metric, how to combine all instances)
CLOUD_RUN_METRICS = {
    "request_count": ("run.googleapis.com/request_count", "REDUCE_SUM"),
    "error_rate": ("run.googleapis.com/request_count", "REDUCE_SUM"),
    "latency_p95_ms": ("run.googleapis.com/request_latencies", "REDUCE_PERCENTILE_95"),
    "memory_utilization": (
        "run.googleapis.com/container/memory/utilizations",
        "REDUCE_PERCENTILE_99",
    ),
}


def rfc3339(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def to_log_entry(raw: dict, service: str) -> LogEntry | None:
    """Keep only what helps an investigation. Caller IP and browser are left out."""
    if "jsonPayload" in raw:
        fields = dict(raw["jsonPayload"])
        message = str(fields.pop("message", ""))
        for name in ("severity", "time", "service", "revision"):
            fields.pop(name, None)
    elif "textPayload" in raw:
        message, fields = raw["textPayload"], {}
    elif "httpRequest" in raw:  # the request log Cloud Run writes by itself
        request = raw["httpRequest"]
        kept = ("requestMethod", "requestUrl", "status", "latency")
        message = "cloud run request"
        fields = {name: request[name] for name in kept if name in request}
    else:
        return None  # e.g. audit records
    severity = raw.get("severity", "DEFAULT")
    return LogEntry(
        time=parse_time(raw["timestamp"]),
        service=service,
        revision=raw.get("resource", {}).get("labels", {}).get("revision_name", ""),
        severity=severity if severity in SEVERITIES else "DEFAULT",
        message=message,
        fields=fields,
    )


def point_value(value: dict) -> float:
    # Whole numbers arrive as text in Google's JSON.
    return float(value.get("doubleValue", value.get("int64Value", 0)))


def setting_value(variable: dict) -> str:
    if "valueSource" in variable:
        return "(from secret)"  # the secret's name is not needed either
    return variable.get("value", "")


class GcpTelemetry(Telemetry):
    def __init__(
        self,
        project: str,
        region: str,
        call_tool=google_api.call_mcp_tool,
        get_json=google_api.get_json,
        sleep=asyncio.sleep,
    ) -> None:
        super().__init__()
        self.sleep = sleep
        self.project = project
        self.region = region
        self.call_tool = call_tool  # swapped for a fake in tests
        self.get_json = get_json

    async def _raw_logs(self, service, start, end, min_severity, message):
        conditions = [
            'resource.type="cloud_run_revision"',
            f'resource.labels.service_name="{service}"',
            f'timestamp>="{rfc3339(start)}"',
            f'timestamp<="{rfc3339(end)}"',
        ]
        if min_severity != "DEFAULT":
            conditions.append(f"severity>={min_severity}")
        if message:  # one of our own fixed messages, never text from an agent
            conditions.append(f'jsonPayload.message="{message}"')

        arguments = {
            "resourceNames": [f"projects/{self.project}"],
            "filter": " AND ".join(conditions),
            "orderBy": "timestamp desc",
            "pageSize": PAGE_SIZE,
        }
        for _ in range(MAX_PAGES):
            page = await self._read_logs(dict(arguments))
            for raw in page.get("entries", []):
                entry = to_log_entry(raw, service)
                if entry:
                    yield entry
            if not page.get("nextPageToken"):
                return
            arguments["pageToken"] = page["nextPageToken"]

    async def _read_logs(self, arguments: dict) -> dict:
        for wait in (*RETRY_WAITS_SECONDS, None):
            try:
                return await self.call_tool(
                    google_api.LOGGING_MCP, "list_log_entries", arguments, self.project
                )
            except google_api.RateLimited:
                if wait is None:
                    raise
                # A little randomness stops several agents retrying at the same moment.
                await self.sleep(wait + random.random())

    async def _metric(self, service, metric, start, end):
        if metric not in CLOUD_RUN_METRICS:
            return await super()._metric(service, metric, start, end)

        metric_type, reducer = CLOUD_RUN_METRICS[metric]
        aggregation = {
            "alignmentPeriod": "60s",
            "perSeriesAligner": "ALIGN_DELTA",
            "crossSeriesReducer": reducer,
        }
        if metric == "error_rate":
            aggregation["groupByFields"] = ["metric.labels.response_code_class"]
        arguments = {
            "name": f"projects/{self.project}",
            "filter": f'metric.type="{metric_type}" AND resource.type="cloud_run_revision" '
            f'AND resource.labels.service_name="{service}"',
            "interval": {"startTime": rfc3339(start), "endTime": rfc3339(end)},
            "aggregation": aggregation,
            "view": "FULL",
        }
        reply = await self.call_tool(
            google_api.MONITORING_MCP, "list_timeseries", arguments, self.project
        )

        totals: dict[datetime, float] = {}
        errors: dict[datetime, float] = {}
        for series in reply.get("timeSeries", []):
            is_5xx = series.get("metric", {}).get("labels", {}).get("response_code_class") == "5xx"
            for point in series.get("points", []):
                moment = parse_time(point["interval"]["endTime"])
                value = point_value(point["value"])
                totals[moment] = totals.get(moment, 0) + value
                if is_5xx:
                    errors[moment] = errors.get(moment, 0) + value

        if metric == "error_rate":
            return [
                MetricPoint(moment, errors.get(moment, 0) / total)
                for moment, total in sorted(totals.items())
                if total
            ]
        return [MetricPoint(moment, value) for moment, value in sorted(totals.items())]

    async def _raw_deploys(self, service):
        url = (
            f"https://run.googleapis.com/v2/projects/{self.project}/locations/{self.region}"
            f"/services/{service}/revisions?pageSize=20"
        )
        reply = await self.get_json(url, self.project)
        deploys = []
        for revision in reply.get("revisions", []):
            container = revision.get("containers", [{}])[0]
            deploys.append(
                Deploy(
                    service=service,
                    revision=revision["name"].rsplit("/", 1)[-1],
                    time=parse_time(revision["createTime"]),
                    image=container.get("image", ""),
                    settings={v["name"]: setting_value(v) for v in container.get("env", [])},
                )
            )
        return deploys
