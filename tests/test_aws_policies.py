"""The IAM policies in infra/aws say what they claim to say."""

import json
from pathlib import Path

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
