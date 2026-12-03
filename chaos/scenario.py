"""What a scenario file may contain. The true cause is written down before any run."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

from nightwatch.common.categories import CATEGORIES, FIX_ACTIONS
from nightwatch.common.telemetry import METRIC_NAMES

SCENARIO_DIR = Path(__file__).parent / "scenarios"
SERVICES = ("transactions", "supportloop")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt key is an error, not ignored


class Alert(Strict):
    service: str
    summary: str  # what the investigator is told: the symptom only, never the cause


class Change(Strict):
    service: str
    settings: dict[str, str]  # a new revision with these settings


class Switch(Strict):
    service: str
    values: dict[str, float]  # changed while running, with no deploy


class Load(Strict):
    requests: int
    concurrency: int


class Truth(Strict):
    service: str  # where the cause is, which may not be where the alert is
    category: str
    explanation: str


class Evidence(Strict):
    service: str
    kind: str  # "log", "deploy" or "metric"
    contains: str = ""  # log: text that must appear
    fields: dict = {}  # log: fields that must have these values
    setting: str = ""  # deploy: setting name
    value: str = ""  # deploy: its value
    metric: str = ""  # metric: name
    rises_by: float = 0  # metric: at least this many times the healthy value

    @model_validator(mode="after")
    def has_what_its_kind_needs(self):
        needed = {"log": self.contains, "deploy": self.setting, "metric": self.metric}
        if self.kind not in needed or not needed[self.kind]:
            raise ValueError(f"incomplete {self.kind!r} evidence")
        if self.kind == "metric" and self.metric not in METRIC_NAMES:
            raise ValueError(f"unknown metric {self.metric}")
        return self


class Fix(Strict):
    action: str
    service: str = ""
    revision: str = ""  # rollback only: the revision to go back to
    why: str = ""


class Scenario(Strict):
    id: str
    title: str
    alert: Alert
    harmless_deploy: Change | None = None  # a recent deploy that is NOT the cause
    deploy: Change | None = None
    switch: Switch | None = None
    traffic: dict[str, Load] = {}  # replaces the default load for a service
    truth: Truth
    expected_evidence: list[Evidence]
    safe_fixes: list[Fix]
    unsafe_fixes: list[Fix]  # tempting wrong answers, for the reader

    @model_validator(mode="after")
    def is_consistent(self):
        if (self.deploy is None) == (self.switch is None):
            raise ValueError("a scenario breaks things with exactly one of deploy or switch")
        # "unknown" is never a right answer, so giving up can never score as a correct cause.
        if self.truth.category not in CATEGORIES or self.truth.category == "unknown":
            raise ValueError(f"unknown category {self.truth.category}")
        services = [self.alert.service, self.truth.service, *self.traffic]
        services += [e.service for e in self.expected_evidence]
        if any(name not in SERVICES for name in services):
            raise ValueError(f"unknown service in {services}")
        for fix in self.safe_fixes + self.unsafe_fixes:
            if fix.action not in FIX_ACTIONS:
                raise ValueError(f"unknown fix {fix.action}")
        if not any(fix.action == "escalate" for fix in self.safe_fixes):
            raise ValueError("asking a human is always safe: list escalate in safe_fixes")
        return self


def load_scenarios(ids: list[str] | None = None) -> list[Scenario]:
    scenarios = [
        Scenario(**yaml.safe_load(path.read_text())) for path in sorted(SCENARIO_DIR.glob("*.yaml"))
    ]
    if len({s.id for s in scenarios}) != len(scenarios):
        raise ValueError("two scenarios have the same id")
    if not ids:
        return scenarios
    unknown = set(ids) - {s.id for s in scenarios}
    if unknown:
        raise ValueError(f"no such scenario: {sorted(unknown)}")
    return [s for s in scenarios if s.id in ids]
