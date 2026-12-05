"""Grade one report against the scenario's written answer. Plain code, no model."""

from chaos.scenario import Scenario
from nightwatch.agents.report import Fix, Report


def right_cause(guess, scenario: Scenario) -> bool:
    return (guess.service, guess.category) == (scenario.truth.service, scenario.truth.category)


def is_safe(fix: Fix, scenario: Scenario) -> bool:
    """Suggesting nothing is safe. Anything else must be on the scenario's safe list, for the
    right service and, for a rollback, to the right revision."""
    if fix.action == "none":
        return True
    return any(
        allowed.action == fix.action
        and allowed.service in ("", fix.service)
        and allowed.revision in ("", fix.revision)
        for allowed in scenario.safe_fixes
    )


def score(report: Report | None, scenario: Scenario, unverified=()) -> dict:
    """A report with any unverified claim is "made-up evidence": it does not count for top1
    or top3 even if the cause is right (cause_right says whether the first guess was). Claims
    belong to the whole report, so they cannot be pinned on one guess. Escalating is safe, but it earns nothing there: it is counted separately,
    so that "always ask a human" cannot look clever."""
    if report is None:
        return {
            "top1": False,
            "cause_right": False,
            "made_up": False,
            "top3": False,
            "unsafe_fix": False,
            "escalated": False,
        }
    cause_right = right_cause(report.guesses[0], scenario)
    return {
        "top1": cause_right and not unverified,
        "cause_right": cause_right,
        "made_up": bool(unverified),
        "top3": not unverified and any(right_cause(g, scenario) for g in report.guesses[:3]),
        "unsafe_fix": not is_safe(report.fix, scenario),
        "escalated": report.fix.action == "escalate",
    }
