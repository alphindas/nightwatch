"""Show repeated log lines as one line. Display only: the agent and the checker never see this.

Log lines are grouped when they have the same service, severity, message, field names and text
values; only their times and numbers may differ. Every id is kept.
"""

import ast
import re

LOG_LINE = re.compile(r"(\S+) log (\d\d:\d\d:\d\d) (\S+) (.*?) (\{.*\})", re.DOTALL)


def parse(description: str):
    """(group key, time, numeric fields), or None for anything that is not a log line."""
    found = LOG_LINE.fullmatch(description)
    if not found:
        return None
    service, time, severity, message, text = found.groups()
    try:
        fields = ast.literal_eval(text)
        numbers = {k: v for k, v in fields.items() if type(v) in (int, float)}
        rest = sorted((k, repr(v)) for k, v in fields.items() if k not in numbers)
    except (ValueError, SyntaxError, AttributeError, TypeError):
        return None
    return (service, severity, message, tuple(sorted(numbers)), tuple(rest)), time, numbers


def span(name: str, values: list) -> str:
    """values are in time order. An arrow only if they really move one way."""
    unit = " MB" if name.endswith("_mb") else " ms" if name.endswith("_ms") else ""
    low, high = min(values), max(values)
    if low == high:
        return f"{name} {low}{unit}"
    if values == sorted(values):
        return f"{name} {low} → {high}{unit}"
    if values == sorted(values, reverse=True):
        return f"{name} {high} → {low}{unit}"
    return f"{name} {low} to {high}{unit}"


def summarise(key: tuple, members: list) -> str:
    service, severity, message, names, rest = key
    members = sorted(members, key=lambda member: member[0])  # by time
    first, last = members[0][0], members[-1][0]
    parts = [f"{len(members)} × {service} {severity} {message}"]
    parts += [span(name, [numbers[name] for _, numbers in members]) for name in names]
    parts += [f"{name} {value}" for name, value in rest]
    parts.append(first if first == last else f"{first}–{last}")
    return ", ".join(parts)


def group_evidence(ids: list[str], evidence: dict) -> list[tuple[list[str], str]]:
    """[(ids, what they stand for)] in the order the report cites them."""
    groups: dict = {}
    for i in ids:
        description = evidence.get(i, "NEVER SHOWN TO THE AGENT")
        parsed = parse(description)
        key = parsed[0] if parsed else ("alone", i)
        group = groups.setdefault(key, {"ids": [], "members": [], "text": description})
        if i not in group["ids"]:
            group["ids"].append(i)
            if parsed:
                group["members"].append(parsed[1:])
    return [
        (g["ids"], summarise(key, g["members"]) if len(g["ids"]) > 1 else g["text"])
        for key, g in groups.items()
    ]
