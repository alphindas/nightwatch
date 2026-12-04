"""What an investigation produces."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from nightwatch.common.categories import CATEGORIES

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


class ReportArguments(BaseModel):
    """The shape submit_report accepts: the same names as the tool's parameters."""

    model_config = ConfigDict(extra="forbid")

    guesses: list[Guess]
    evidence_ids: list[str]
    fix_action: str
    fix_service: str = ""
    fix_revision: str = ""
    fix_reason: str = ""


class Fix(BaseModel):
    action: str
    service: str = ""
    revision: str = ""
    reason: str = ""


class Report(BaseModel):
    guesses: list[Guess]  # best first, at most three
    evidence_ids: list[str]
    fix: Fix  # a suggestion only; nothing is carried out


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
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0  # time to report, without any waiting for the rate limit
    wait_seconds: float = 0.0
    model: str = ""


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
    lines += ["", "## Evidence"]
    lines += [f"- `{i}` {result.evidence[i]}" for i in result.report.evidence_ids]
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
