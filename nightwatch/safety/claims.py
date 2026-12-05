"""Check a report's claims against the real data. Plain code, no model.

It only reports. A report with an unverified claim is not sent back to the model.

Three checks:
  listed changes  every entry in setting_changes: that deploy really changed that setting,
                  from that value to that value
  cited ids       every id in evidence_ids, or written in the text, was really shown
  ruled out       ids and setting claims in the rejected causes are checked the same way
  text            a clause that says a setting was changed must be about a setting that some
                  deploy really changed, and that change must be listed in setting_changes
Setting names come from the deploy data; none are written here. The text check goes by
wording and has blind spots: see docs/evals-and-guardrails.md.
"""

import re
from itertools import pairwise

from nightwatch.common.categories import CATEGORIES
from nightwatch.common.telemetry import Telemetry

SERVICES = ("transactions", "supportloop")
DEPLOY_HISTORY = 100
CUT = 300  # the tools cut long values here, so claims are compared the same way

CITED = re.compile(r"\b[LMD][1-9]\d{0,2}\b")
# Written like a setting name: capitals joined by underscores.
SETTING_LIKE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
CLAUSE_END = re.compile(r"[.;!?](?:\s+|$)|,\s+|\n+")
CHANGE_WORDS = re.compile(
    r"\b(changed|changes|increased|increases|decreased|decreases|reduced|reduces|raised|raises|"
    r"lowered|lowers|updated|updates|switched|switches|modified|modifies|introduced|introduces|"
    r"removed|removes|added|adds|disabled|enabled|dropped|(?:change|increase|decrease|reduction)"
    r"\s+(?:to|of|in))\b",
    re.IGNORECASE,
)
# "set" also describes a current value, so it counts only next to a word for a deploy.
SET_BY_DEPLOY = re.compile(r"\b(set|sets|setting it)\b", re.IGNORECASE)
DEPLOY_WORDS = re.compile(r"\b(deploy\w*|revision|release|rollout)\b", re.IGNORECASE)
# Advice and denials are not claims that something was changed.
NOT_A_CLAIM = re.compile(
    r"\b(should|need\w*|consider|recommend\w*|suggest\w*|must|could|would|might|may|will|"
    r"please|not|no|never|none|nothing|without|unchanged)\b|n't\b",
    re.IGNORECASE,
)
IMPERATIVE = re.compile(
    r"^\s*(set|revert|increase|decrease|raise|lower|change|roll)\b", re.IGNORECASE
)


def _short(value) -> str:
    """A value as the model was shown it, and "" for a setting that is not there."""
    if value is None:
        return ""
    value = str(value)
    return value[:CUT] + "..." if len(value) > CUT else value


async def read_history(telemetry: Telemetry) -> tuple[set, dict]:
    """(every setting name, {(service, revision): {name: (before, after)}}). A revision with
    no earlier one to compare with is not in the second."""
    names: set[str] = set()
    changes: dict[tuple[str, str], dict] = {}
    for service in SERVICES:
        deploys = await telemetry.get_deploys(service, limit=DEPLOY_HISTORY)  # newest first
        for deploy in deploys:
            names |= set(deploy.settings)
        for newer, older in pairwise(deploys):
            changed = {}
            for name in {*newer.settings, *older.settings}:
                before, after = older.settings.get(name), newer.settings.get(name)
                if before != after:
                    changed[name] = (_short(before), _short(after))
            changes[(service, newer.revision)] = changed
    return names, changes


def check_listed(listed: list, changes: dict) -> tuple[list[str], set[str]]:
    """(what is wrong, names of the settings whose listed change is true)."""
    problems, true_names = [], set()
    for item in listed:
        said = f"{item.service} {item.revision} {item.setting} {item.before!r} -> {item.after!r}"
        key = (item.service, item.revision)
        if key not in changes:
            problems.append(f"listed change {said}: no such deploy with an earlier one to compare")
        elif item.setting not in changes[key]:
            problems.append(f"listed change {said}: that deploy did not change this setting")
        elif changes[key][item.setting] != (item.before.strip(), item.after.strip()):
            before, after = changes[key][item.setting]
            problems.append(f"listed change {said}: it really went {before!r} -> {after!r}")
        else:
            true_names.add(item.setting)
    return problems, true_names


def claimed_settings(text: str, names: set[str]) -> list[str]:
    """Setting names (real or merely written like one) said to have been changed."""
    found = []
    for clause in CLAUSE_END.split(text):
        if NOT_A_CLAIM.search(clause) or IMPERATIVE.search(clause):
            continue
        says_change = CHANGE_WORDS.search(clause) or (
            SET_BY_DEPLOY.search(clause) and DEPLOY_WORDS.search(clause)
        )
        if not says_change:
            continue
        mentioned = [n for n in names if re.search(rf"\b{re.escape(n)}\b", clause, re.IGNORECASE)]
        mentioned += [w for w in SETTING_LIKE.findall(clause) if w not in names]
        found += sorted(set(mentioned))
    return list(dict.fromkeys(found))


def alternative_problem(report) -> str:
    """Empty if the report rules out at least one other cause and says why. A report that
    names no cause ("unknown") does not need to."""
    best = report.guesses[0]
    if best.category == "unknown":
        return ""
    if not report.ruled_out:
        return "none is named"
    for other in report.ruled_out:
        known = other.service in SERVICES and other.category in CATEGORIES
        different = (other.service, other.category) != (best.service, best.category)
        if known and different and other.category != "unknown" and other.reason.strip():
            return ""
    return "none is a different, listed cause with a reason"


async def check_claims(
    report, evidence: dict, telemetry: Telemetry, require_listed: bool = True
) -> list[str]:
    """Every claim in the report that could not be verified. Empty means none was found.

    require_listed=False is for reports written before setting_changes existed: they are
    only faulted for claims that are false, not for leaving a true one unlisted.
    """
    names, changes = await read_history(telemetry)
    problems, listed = check_listed(report.setting_changes, changes)
    ever_changed = {name for changed in changes.values() for name in changed}

    texts = [guess.explanation for guess in report.guesses] + [report.fix.reason]
    texts += [other.reason for other in report.ruled_out]
    cited = list(report.evidence_ids)
    for other in report.ruled_out:
        cited += other.evidence_ids
    for text in texts:
        cited += CITED.findall(text)
    problems += [
        f"cites {i}, which was never shown" for i in dict.fromkeys(cited) if i not in evidence
    ]

    for name in dict.fromkeys(n for text in texts for n in claimed_settings(text, names)):
        if name not in names:
            problems.append(f"says {name} was changed: no deploy has a setting of that name")
        elif name not in ever_changed:
            problems.append(f"says {name} was changed: no deploy changed it")
        elif require_listed and name not in listed:
            problems.append(f"says {name} was changed: not truthfully listed in setting_changes")
    return problems
