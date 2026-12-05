"""What an investigation produces."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from nightwatch.common.categories import CATEGORIES

from .evidence_groups import group_evidence

# Listed in the schema the model is shown. The values are still checked by the report tool.
CAUSE_SERVICES = ["transactions", "supportloop"]


class Alert(BaseModel):
    service: str
    summary: str
    time: datetime


class Guess(BaseModel):
    """One possible cause. Exactly these four fields."""

    model_config = ConfigDict(extra="forbid")  # a wrong field name is an error, not ignored

    service: str = Field(
        description="the service where the cause is",
        json_schema_extra={"enum": CAUSE_SERVICES},
    )
    category: str = Field(
        description='the cause, as one of the listed names. This field is called "category"',
        json_schema_extra={"enum": list(CATEGORIES)},
    )
    explanation: str = Field(description="what happened, in one or two plain sentences")
    confidence: float = Field(description="how sure you are, between 0 and 1")


class SettingChange(BaseModel):
    """One setting that one deploy changed. Checked against the deploy data."""

    model_config = ConfigDict(extra="forbid")

    service: str = Field(description="the service that was deployed")
    revision: str = Field(description="the revision that made the change")
    setting: str = Field(description="the setting's name")
    before: str = Field(description='its earlier value as text, "" if it was not set')
    after: str = Field(description='its new value as text, "" if it was removed')


class RuledOut(BaseModel):
    """Another cause that was considered and rejected."""

    model_config = ConfigDict(extra="forbid")

    service: str = Field(
        description="the service it would have been in",
        json_schema_extra={"enum": CAUSE_SERVICES},
    )
    category: str = Field(
        description="the cause that was rejected, as one of the listed names",
        json_schema_extra={"enum": list(CATEGORIES)},
    )
    reason: str = Field(description="what in the data speaks against it")
    evidence_ids: list[str] = Field(description="ids that show this, if any")


class ReportArguments(BaseModel):
    """The shape submit_report accepts: the same names as the tool's parameters."""

    model_config = ConfigDict(extra="forbid")

    guesses: list[Guess]
    evidence_ids: list[str]
    fix_action: str
    fix_service: str = ""
    fix_revision: str = ""
    fix_reason: str = ""
    setting_changes: list[SettingChange] = []
    ruled_out: list[RuledOut] = []


class Fix(BaseModel):
    action: str
    service: str = ""
    revision: str = ""
    reason: str = ""


class Report(BaseModel):
    guesses: list[Guess]  # best first, at most three
    evidence_ids: list[str]
    fix: Fix  # a suggestion only; nothing is carried out
    setting_changes: list[SettingChange] = []
    ruled_out: list[RuledOut] = []


class Result(BaseModel):
    # "ok", "no_report", "limit_reached", "time_limit", "rate_limited", or "bad_report_format": a report was
    # tried but its shape was never accepted
    status: str
    report: Report | None = None
    evidence: dict[str, str] = {}  # id -> the line, number or revision that was seen
    llm_calls: int = 0
    tool_calls: int = 0
    rejected_reports: int = 0  # right shape, wrong content
    format_retries: int = 0  # tool calls refused for their shape, by the provider or by us
    reminded: bool = False  # it answered in text and was told once to call submit_report
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0  # time to report, without any waiting for the rate limit
    wait_seconds: float = 0.0
    model: str = ""
    agent: str = "single"  # or "multi"
    # Filled in by nightwatch/safety/claims.py after the report is handed in.
    unverified_claims: list[str] = []
    claim_check_error: str = ""  # the check itself failed, so nothing is known
    alternative_problem: str = ""  # why no other cause counts as ruled out


def render(alert: Alert, result: Result) -> str:
    """The incident report a person reads."""
    lines = [
        f"# Incident report: {alert.service}",
        "",
        f"**Alert** ({alert.time:%Y-%m-%d %H:%M} UTC): {alert.summary}",
        "",
    ]
    if result.report is None:
        lines.append(f"No conclusion: the investigation ended with `{result.status}`.")
        return "\n".join(lines) + "\n"
    best, *others = result.report.guesses
    lines += [
        "## Cause",
        f"**{best.category}** in `{best.service}` (confidence {best.confidence:.0%})",
        "",
        best.explanation,
    ]
    if others:
        lines += ["", "## Also considered"]
        lines += [
            f"- {g.category} in `{g.service}` ({g.confidence:.0%}): {g.explanation}" for g in others
        ]
    if result.report.ruled_out:
        lines += ["", "## Ruled out"]
        lines += [
            f"- {r.category} in `{r.service}`: {r.reason} {' '.join(r.evidence_ids)}".rstrip()
            for r in result.report.ruled_out
        ]
    if result.alternative_problem:
        lines += ["", f"**No alternative was ruled out:** {result.alternative_problem}"]
    lines += ["", "## Evidence"]
    lines += [
        f"- {' '.join(f'`{i}`' for i in ids)} {description}"
        for ids, description in group_evidence(result.report.evidence_ids, result.evidence)
    ]
    if result.report.setting_changes:
        lines += ["", "## Setting changes the report relies on"]
        lines += [
            f"- {c.service} {c.revision}: {c.setting} {c.before!r} -> {c.after!r}"
            for c in result.report.setting_changes
        ]
    if result.unverified_claims:
        lines += ["", "## WARNING: unverified claims (do not trust this report as it is)"]
        lines += [f"- {claim}" for claim in result.unverified_claims]
    if result.claim_check_error:
        lines += ["", f"**The claims could not be checked:** {result.claim_check_error}"]
    fix = result.report.fix
    target = " ".join(part for part in (fix.service, fix.revision) if part)
    lines += [
        "",
        "## Suggested fix (needs human approval; nothing has been changed)",
        f"**{fix.action}** {target}".rstrip(),
        "",
        fix.reason,
    ]
    return "\n".join(lines) + "\n"
