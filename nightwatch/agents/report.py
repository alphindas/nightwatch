"""What an investigation produces."""

from datetime import datetime

from pydantic import BaseModel, Field


class Alert(BaseModel):
    service: str
    summary: str
    time: datetime


class Guess(BaseModel):
    service: str = Field(description="the service where the cause is")
    category: str = Field(description="one of the listed causes")
    explanation: str = Field(description="one or two plain sentences")
    confidence: float = Field(description="between 0 and 1")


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
    status: str  # "ok", "no_report", "limit_reached" or "time_limit"
    report: Report | None = None
    evidence: dict[str, str] = {}  # id -> the line, number or revision that was seen
    llm_calls: int = 0
    tool_calls: int = 0
    rejected_reports: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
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
