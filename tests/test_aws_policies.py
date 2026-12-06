"""The IAM policies in infra/aws say what they claim to say."""

import json
from pathlib import Path

import pytest

from chaos.aws import AWS_SETTINGS
from chaos.runner import HEALTHY_SETTINGS

POLICIES = Path(__file__).resolve().parent.parent / "infra/aws/policies"


def statements(name):
    return json.loads((POLICIES / name).read_text())["Statement"]


def test_lab_role_can_only_call_the_two_function_urls():
    found = statements("nightwatch-lab.json")
    assert [s["Action"] for s in found] == ["lambda:InvokeFunctionUrl", "lambda:InvokeFunction"]
    for statement in found:
        assert statement["Effect"] == "Allow"
        for arn in statement["Resource"]:
            assert "*" not in arn
            function = arn.split(":function:")[1].split(":")[0]
            assert function in ("transactions", "supportloop")
    assert found[1]["Condition"] == {"Bool": {"lambda:InvokedViaFunctionUrl": "true"}}


def test_only_the_owners_login_may_become_the_lab_role():
    (trust,) = statements("nightwatch-lab-trust.json")
    assert trust["Principal"] == {
        "AWS": "arn:aws:iam::ACCOUNT_ID:role/managed/AccountFullAccessRole"
    }
    assert trust["Action"] == "sts:AssumeRole"


def test_no_account_number_is_committed():
    for path in POLICIES.glob("*.json"):
        assert not any(part.isdigit() and len(part) == 12 for part in path.read_text().split(":"))


def actions(name):
    found = []
    for statement in statements(name):
        action = statement["Action"]
        found += [action] if isinstance(action, str) else action
    return sorted(found)


def test_investigator_reads_the_apps_and_writes_only_its_own_logs_and_reports():
    assert actions("nightwatch-investigator.json") == [
        "cloudwatch:GetMetricData",
        "lambda:GetAlias",
        "lambda:ListVersionsByFunction",
        "logs:CreateLogStream",
        "logs:FilterLogEvents",
        "logs:PutLogEvents",
        "sns:Publish",
        "ssm:GetParameter",
    ]
    by_sid = {s["Sid"]: s["Resource"] for s in statements("nightwatch-investigator.json")}
    assert by_sid["WriteItsOwnLogs"].endswith("log-group:/aws/lambda/nightwatch:*")
    # The apps' parameters hold the switches, which would give it the answer.
    assert by_sid["ReadOnlyItsOwnParameters"].endswith(":parameter/nightwatch/*")
    assert by_sid["SendReportsAndNothingElse"].endswith(":nightwatch-reports")
    # It must not read its own logs: nothing there is evidence about the apps.
    assert not [arn for arn in by_sid["ReadTheTwoLogGroups"] if "nightwatch" in arn.split(":")[-2]]


def test_the_investigator_role_is_for_my_login_and_for_lambda_only():
    principals = [s["Principal"] for s in statements("nightwatch-investigator-trust.json")]
    assert principals == [
        {"AWS": "arn:aws:iam::ACCOUNT_ID:role/managed/AccountFullAccessRole"},
        {"Service": "lambda.amazonaws.com"},
    ]


@pytest.mark.parametrize("service", ["transactions", "supportloop"])
def test_a_service_can_only_write_its_own_switches(service):
    for statement in statements(f"{service}-runtime.json"):
        if statement["Action"] == "ssm:PutParameter":
            assert statement["Resource"].endswith(f":parameter/{service}/runtime-flags")
        if statement["Action"] == "ssm:GetParameter":
            assert all(f":parameter/{service}/" in arn for arn in statement["Resource"])


def test_only_supportloop_may_call_transactions():
    assert "lambda:InvokeFunctionUrl" in actions("supportloop-runtime.json")
    assert "lambda:InvokeFunction" in actions("supportloop-runtime.json")
    assert not [a for a in actions("transactions-runtime.json") if a.startswith("lambda:")]


def test_nothing_may_delete_and_no_action_is_a_wildcard():
    for path in POLICIES.glob("*.json"):
        if path.name.endswith("trust.json"):
            continue
        for action in actions(path.name):
            assert "Delete" not in action and "*" not in action, (path.name, action)


def test_the_guide_sets_the_settings_the_runner_expects():
    guide = (POLICIES.parents[2] / "docs/aws.md").read_text()
    for service, settings in HEALTHY_SETTINGS.items():
        for name, value in {**settings, **AWS_SETTINGS[service]}.items():
            assert f'"{name}": "{value}"' in guide, (service, name)


def test_the_remediator_can_change_only_the_two_apps_and_delete_nothing():
    assert actions("nightwatch-remediator.json") == [
        "lambda:GetAlias",
        "lambda:GetFunctionConfiguration",
        "lambda:GetFunctionUrlConfig",
        "lambda:InvokeFunction",
        "lambda:InvokeFunctionUrl",
        "lambda:ListVersionsByFunction",
        "lambda:PublishVersion",
        "lambda:UpdateAlias",
        "lambda:UpdateFunctionConfiguration",
    ]  # no iam:PassRole, so it cannot give a function another role
    for statement in statements("nightwatch-remediator.json"):
        for arn in statement["Resource"]:
            assert arn.split(":function:")[1].split(":")[0] in ("transactions", "supportloop")


def test_only_my_login_may_become_the_remediator():
    (trust,) = statements("nightwatch-remediator-trust.json")
    assert trust["Principal"] == {
        "AWS": "arn:aws:iam::ACCOUNT_ID:role/managed/AccountFullAccessRole"
    }
