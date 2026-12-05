from pathlib import Path

import yaml

from evals.require_all_scored import problems

WORKFLOW = Path(".github/workflows/ci.yml")


def test_unscored_and_missing_scenarios_fail_the_build():
    ok = {"id": "a", "valid": True, "status": "ok"}
    assert problems({"planned": ["a"], "scenarios": [ok]}) == []
    bad = [
        {"id": "b", "valid": False, "problems": ["clock"]},
        {"id": "c", "valid": True, "status": "no_report"},
    ]
    found = problems({"planned": ["a", "b", "c", "d"], "scenarios": [ok, *bad]})
    assert [line.split(":")[0] for line in found] == ["d", "b", "c"]


def test_the_workflow_uses_no_secrets_and_no_real_model():
    text = WORKFLOW.read_text()
    assert "secrets." not in text and "--real-llm" not in text and "id-token" not in text
    assert yaml.safe_load(text)["permissions"] == {"contents": "read"}
