"""The report as a plain-text email. SNS email shows no formatting, so there is none."""

from nightwatch.agents.evidence_groups import group_evidence
from nightwatch.agents.report import Alert, Result

# SNS limits: a subject under 100 characters, a message of at most 256 KB.
MAX_SUBJECT = 99
MAX_BODY_BYTES = 200_000
WHERE_IS_THE_REST = "Full transcript: CloudWatch log group /aws/lambda/nightwatch"


def subject(alert: Alert, result: Result) -> str:
    what = (
        result.report.guesses[0].category if result.report else f"no conclusion ({result.status})"
    )
    return f"NightWatch: {alert.service}: {what}"[:MAX_SUBJECT]


def flags(result: Result) -> list[str]:
    """What the checker, which is plain code, found wrong with the report."""
    found = [f"UNVERIFIED CLAIM: {claim}" for claim in result.unverified_claims]
    if result.claim_check_error:
        found.append(f"The claims could not be checked: {result.claim_check_error}")
    if result.alternative_problem:
        found.append(f"No alternative was ruled out: {result.alternative_problem}")
    return found


def fix_lines(result: Result) -> list[str]:
    fix = result.report.fix
    target = " ".join(part for part in (fix.service, fix.revision) if part)
    lines = [
        "SUGGESTED FIX (needs your approval; nothing has been changed)",
        f"{fix.action} {target}".rstrip(),
    ]
    if fix.reason:
        lines.append(fix.reason)
    return lines


def body(alert: Alert, result: Result) -> str:
    lines = [
        f"Incident report: {alert.service}",
        f"Alert at {alert.time:%Y-%m-%d %H:%M:%S} UTC: {alert.summary}",
        "",
    ]
    if result.report is None:
        lines += [f"No conclusion: the investigation ended with {result.status}.", ""]
    else:
        best, *others = result.report.guesses
        lines += [
            "CAUSE",
            f"{best.category} in {best.service} (confidence {best.confidence:.0%})",
            best.explanation,
            "",
        ]
        if others:
            lines.append("ALSO CONSIDERED")
            lines += [f"- {g.category} in {g.service} ({g.confidence:.0%})" for g in others]
            lines.append("")
        lines.append("EVIDENCE")
        lines += [
            f"- {' '.join(ids)}: {description}"
            for ids, description in group_evidence(result.report.evidence_ids, result.evidence)
        ]
        lines.append("")
        if result.report.ruled_out:
            lines.append("RULED OUT")
            lines += [
                f"- {r.category} in {r.service}: {r.reason} {' '.join(r.evidence_ids)}".rstrip()
                for r in result.report.ruled_out
            ]
            lines.append("")
        lines += ["CHECKER FLAGS"]
        found = flags(result)
        lines += [f"- {flag}" for flag in found] or [
            "- none (this does not prove the conclusion is right)"
        ]
        if result.unverified_claims:
            lines.append("Do not trust this report as it is.")
        lines += ["", *fix_lines(result), ""]
    used = f"model calls: {result.llm_calls} | tokens: {result.input_tokens} in, "
    lines += [
        f"Model: {result.model} | agent: {result.agent} | {used}{result.output_tokens} out",
        WHERE_IS_THE_REST,
    ]
    text = "\n".join(lines) + "\n"
    return text.encode()[:MAX_BODY_BYTES].decode(errors="ignore")
