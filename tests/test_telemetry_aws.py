"""The AWS backend, offline. botocore's Stubber checks every request and reply against the
real shape of the AWS API, and fails if a call is made that was not expected."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from botocore.stub import ANY, Stubber

from nightwatch.agents.report import Alert
from nightwatch.agents.tools import Toolbox
from nightwatch.common import aws_api, telemetry_aws
from nightwatch.common.telemetry import LocalTelemetry, make_telemetry
from nightwatch.common.telemetry_aws import AwsTelemetry

START = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
END = START + timedelta(minutes=10)
STREAM = "2026/12/04/[3]0a1b2c"
INVESTIGATOR = "arn:aws:sts::123456789012:assumed-role/nightwatch-investigator/session"
REPORT = (
    "REPORT RequestId: abc\tDuration: 26.73 ms\tBilled Duration: 27 ms\t"
    "Memory Size: 512 MB\tMax Memory Used: 128 MB\t\n"
)


def run(coroutine):
    return asyncio.run(coroutine)


class FakeAws:
    """Real boto3 clients with pretend keys, whose replies are queued in advance."""

    def __init__(self):
        session = boto3.session.Session(
            aws_access_key_id="test", aws_secret_access_key="test", region_name="ap-southeast-2"
        )
        clients = [session.client(name) for name in ("logs", "cloudwatch", "lambda", "sts")]
        self.stubs = [Stubber(client) for client in clients]
        self.logs, self.cloudwatch, self.functions, sts = self.stubs
        for stub in self.stubs:
            stub.activate()
        sts.add_response("get_caller_identity", {"Arn": INVESTIGATOR}, {})
        self.telemetry = AwsTelemetry("ap-southeast-2", *clients)

    def log_page(self, events, next_token=None, **expected):
        params = {
            "logGroupName": "/aws/lambda/transactions",
            "startTime": ANY,
            "endTime": ANY,
            "startFromHead": False,
            "limit": telemetry_aws.PAGE_SIZE,
            **expected,
        }
        reply = {"events": events}
        if next_token:
            reply["nextToken"] = next_token
        self.logs.add_response("filter_log_events", reply, params)

    def metric(self, name, statistic, points):
        query = {
            "Id": "wanted",
            "MetricStat": {
                "Metric": {
                    "Namespace": "AWS/Lambda",
                    "MetricName": name,
                    "Dimensions": [
                        {"Name": "FunctionName", "Value": "transactions"},
                        {"Name": "Resource", "Value": "transactions:live"},
                    ],
                },
                "Period": 60,
                "Stat": statistic,
            },
        }
        result = {
            "Id": "wanted",
            "Timestamps": [minute(m) for m, _ in points],
            "Values": [value for _, value in points],
        }
        self.cloudwatch.add_response(
            "get_metric_data",
            {"MetricDataResults": [result]},
            {
                "MetricDataQueries": [query],
                "StartTime": START,
                "EndTime": END,
                "ScanBy": "TimestampAscending",
            },
        )

    def done(self):
        for stub in self.stubs:
            stub.assert_no_pending_responses()


def minute(number):
    return START + timedelta(minutes=number)


def event(seconds, message, stream=STREAM):
    moment = START + timedelta(seconds=seconds)
    return {
        "timestamp": int(moment.timestamp() * 1000),
        "message": message,
        "logStreamName": stream,
    }


def app_line(seconds, message, severity="INFO", **fields):
    line = {"time": "x", "severity": severity, "message": message, "revision": "3", **fields}
    return event(seconds, json.dumps(line) + "\n")


# ---------- logs ----------


def test_log_lines_become_entries():
    aws = FakeAws()
    aws.log_page(
        [
            app_line(4, "database query timed out", "ERROR", timeout_ms=50),
            event(3, REPORT),
            event(2, "Traceback (most recent call last):\n"),
            event(1, "START RequestId: abc Version: 3\n"),
            event(0, "END RequestId: abc\n"),
        ]
    )

    entries = run(aws.telemetry.get_logs("transactions", START, END))

    assert [entry.message for entry in entries] == [  # oldest first, noise gone
        "Traceback (most recent call last):",
        "lambda invocation",
        "database query timed out",
    ]
    assert {entry.revision for entry in entries} == {"transactions-00003"}
    assert entries[1].severity == "INFO"
    assert entries[1].fields == {
        "duration_ms": 26.73,
        "memory_size_mb": 512,
        "max_memory_used_mb": 128,
    }
    assert entries[2].severity == "ERROR"
    assert entries[2].fields == {"timeout_ms": 50}
    aws.done()


def test_failed_invocations_are_errors():
    aws = FakeAws()
    failed = REPORT.rstrip() + "\tStatus: error\tError Type: Runtime.OutOfMemory\n"
    aws.log_page([event(2, failed), event(1, "abc Task timed out after 3.00 seconds\n")])

    entries = run(aws.telemetry.get_logs("transactions", START, END, min_severity="ERROR"))

    assert [entry.severity for entry in entries] == ["ERROR", "ERROR"]
    assert entries[1].fields["error_type"] == "Runtime.OutOfMemory"


def test_empty_pages_are_followed_and_search_text_is_never_sent():
    aws = FakeAws()
    aws.log_page([], next_token="more")  # AWS may send an empty page with more to come
    aws.log_page([app_line(1, "slow database query")], nextToken="more")

    entries = run(aws.telemetry.get_logs("transactions", START, END, text="slow"))

    assert [entry.message for entry in entries] == ["slow database query"]
    aws.done()


def test_too_many_pages_is_refused_not_cut(monkeypatch):
    monkeypatch.setattr(telemetry_aws, "MAX_PAGES", 1)
    aws = FakeAws()
    aws.log_page([app_line(1, "request finished")], next_token="more")

    with pytest.raises(ValueError, match="shorter time window"):
        run(aws.telemetry.get_logs("transactions", START, END))


def test_the_lab_is_hidden():
    aws = FakeAws()
    aws.log_page([app_line(2, "request finished"), app_line(1, "POST /admin/chaos")])

    entries = run(aws.telemetry.get_logs("transactions", START, END))

    assert [entry.message for entry in entries] == ["request finished"]
    assert aws.telemetry.removed_line_count == 1


# ---------- metrics ----------


def test_error_rate_from_function_url_metrics():
    aws = FakeAws()
    aws.metric("UrlRequestCount", "Sum", [(0, 10), (1, 4)])
    aws.metric("Url5xxCount", "Sum", [(1, 2)])  # minute 0 had no errors, so no point

    points = run(aws.telemetry.get_metric("transactions", "error_rate", START, END))

    assert [(point.time, point.value) for point in points] == [(minute(0), 0), (minute(1), 0.5)]
    aws.done()


@pytest.mark.parametrize(
    "metric,name,statistic",
    [
        ("request_count", "UrlRequestCount", "Sum"),
        ("latency_p95_ms", "UrlRequestLatency", "p95"),
    ],
)
def test_request_count_and_latency(metric, name, statistic):
    aws = FakeAws()
    aws.metric(name, statistic, [(0, 7)])

    points = run(aws.telemetry.get_metric("transactions", metric, START, END))

    assert [point.value for point in points] == [7]
    aws.done()


def test_app_metrics_come_from_logs():
    aws = FakeAws()
    aws.log_page(
        [app_line(1, "request finished", memory_mb=90)],
        filterPattern='{ $.message = "request finished" }',
    )

    points = run(aws.telemetry.get_metric("transactions", "memory_mb", START, END))

    assert [point.value for point in points] == [90]
    aws.done()


def test_memory_utilization_comes_from_report_lines():
    aws = FakeAws()
    higher = REPORT.replace("Used: 128 MB", "Used: 256 MB")
    aws.log_page([event(2, higher), event(1, REPORT)], filterPattern='"REPORT RequestId"')

    points = run(aws.telemetry.get_metric("transactions", "memory_utilization", START, END))

    assert [(point.time, point.value) for point in points] == [(START, 0.5)]
    aws.done()


# ---------- deploys ----------


def version(number, modified, **variables):
    return {
        "Version": number,
        "LastModified": modified,
        "CodeSha256": "abc",
        "Environment": {"Variables": variables},
    }


def add_deploys(aws, versions, live="1"):
    aws.functions.add_response(
        "get_alias", {"FunctionVersion": live}, {"FunctionName": "transactions", "Name": "live"}
    )
    aws.functions.add_response(
        "list_versions_by_function",
        {"Versions": versions[:2], "NextMarker": "more"},
        {"FunctionName": "transactions"},
    )
    aws.functions.add_response(
        "list_versions_by_function",
        {"Versions": versions[2:]},
        {"FunctionName": "transactions", "Marker": "more"},
    )


def test_deploys_are_published_versions_with_secrets_hidden():
    aws = FakeAws()
    add_deploys(
        aws,  # after a rollback: version 2 is newer, but version 1 serves the traffic
        [
            version("$LATEST", "2026-12-04T09:30:00.000+0000", DB_POOL_SIZE="99"),
            version("1", "2026-12-04T08:00:00.000+0000", DB_POOL_SIZE="10"),
            version(
                "2",
                "2026-12-04T09:00:00.000+0000",
                DB_POOL_SIZE="1",
                ADMIN_TOKEN="hunter2",
                ADMIN_TOKEN_PARAMETER="/transactions/admin-token",
            ),
        ],
    )

    deploys = run(aws.telemetry.get_deploys("transactions"))

    assert [(d.revision, d.serving) for d in deploys] == [
        ("transactions-00002", False),
        ("transactions-00001", True),
    ]
    assert deploys[0].image == "code-sha256:abc"
    assert deploys[0].settings == {
        "DB_POOL_SIZE": "1",
        "ADMIN_TOKEN": "(hidden)",
        "ADMIN_TOKEN_PARAMETER": "(from parameter)",
    }
    aws.done()


def test_unreadable_settings_are_not_shown_as_empty():
    aws = FakeAws()
    broken = version("1", "2026-12-04T08:00:00.000+0000")
    broken["Environment"] = {"Error": {"ErrorCode": "AccessDeniedException"}}
    add_deploys(aws, [broken])

    with pytest.raises(ValueError, match="cannot read the settings"):
        run(aws.telemetry.get_deploys("transactions"))


def test_agent_sees_which_revision_serves_only_when_known(tmp_path):
    (tmp_path / "deploys.json").write_text(
        json.dumps(
            [{"service": "transactions", "revision": "r1", "time": START.isoformat(), "env": {}}]
        )
    )
    aws = FakeAws()
    add_deploys(aws, [version("1", "2026-12-04T08:00:00.000+0000")])
    alert = Alert(service="transactions", summary="slow", time=END)

    def shown(telemetry):
        return run(Toolbox(telemetry, alert, 5).get_deploys("transactions"))["results"][0]

    assert shown(aws.telemetry)["serving_traffic_now"] is True
    assert "serving_traffic_now" not in shown(LocalTelemetry(tmp_path))


def test_mode_aws(tmp_path, monkeypatch):
    monkeypatch.setenv("NIGHTWATCH_MODE", "aws")
    monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
    # Pretend keys, and none of this machine's own AWS settings.
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    checked = []
    monkeypatch.setattr(
        aws_api, "require_investigator_role", lambda region, sts: checked.append(region)
    )
    assert isinstance(make_telemetry(), AwsTelemetry)
    assert checked == ["ap-southeast-2"]


# ---------- only the read-only role may run aws mode ----------


def sts_that_says(arn=None, error=None):
    client = boto3.session.Session(
        aws_access_key_id="test", aws_secret_access_key="test", region_name="ap-southeast-2"
    ).client("sts")
    stub = Stubber(client)
    if error:
        stub.add_client_error("get_caller_identity", service_error_code=error)
    else:
        stub.add_response("get_caller_identity", {"Arn": arn}, {})
    stub.activate()
    return client


def test_the_investigator_role_is_accepted():
    aws_api.require_investigator_role("ap-southeast-2", sts_that_says(INVESTIGATOR))


@pytest.mark.parametrize(
    "arn, who",
    [
        (
            "arn:aws:sts::123456789012:assumed-role/AccountFullAccessRole/me",
            "AccountFullAccessRole",
        ),
        ("arn:aws:sts::123456789012:assumed-role/nightwatch-investigator-admin/me", "-admin"),
        ("arn:aws:sts::123456789012:assumed-role/admin/nightwatch-investigator", "as admin"),
        ("arn:aws:iam::123456789012:user/nightwatch-investigator", "user/"),
        ("arn:aws:iam::123456789012:root", "as root"),
    ],
)
def test_every_other_identity_is_refused_with_instructions(arn, who):
    with pytest.raises(aws_api.WrongRole) as refused:
        aws_api.require_investigator_role("ap-southeast-2", sts_that_says(arn))
    message = str(refused.value)
    assert who in message
    assert "export AWS_PROFILE=nightwatch-investigator" in message
    assert "123456789012:role" not in message


def test_a_failed_login_explains_what_to_do():
    with pytest.raises(aws_api.WrongRole, match="export AWS_PROFILE=nightwatch-investigator"):
        aws_api.require_investigator_role("ap-southeast-2", sts_that_says(error="ExpiredToken"))


def test_a_missing_profile_explains_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_PROFILE", "nightwatch-investigator")
    with pytest.raises(aws_api.WrongRole, match="could not log in"):
        AwsTelemetry("ap-southeast-2")
