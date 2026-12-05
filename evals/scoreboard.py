"""Turn a results file into a table.

python -m evals.scoreboard                       the newest results
python -m evals.scoreboard path/to/results.json
"""

import argparse
import json
from pathlib import Path
from statistics import median

RESULTS_DIR = Path("evals/results")
FAKE_WARNING = (
    "> **FAKE MODEL: these are NOT real results.** A few fixed rules stood in for the model,\n"
    "> to test the machinery. The scores say nothing about how well NightWatch investigates."
)


def money(value) -> str:
    return "n/a" if value is None else f"${value:.4f}"


def escalation_rate(scored: list) -> str:
    """How often NightWatch handed the decision to a person instead of proposing a change."""
    escalated = [row.get("escalated") for row in scored]
    if None in escalated:  # results saved before this was recorded
        return "n/a"
    return f"{sum(escalated)}/{len(escalated)} ({sum(escalated) / len(escalated):.0%})"


def format_retries(scored: list) -> str:
    """Tool calls the model had to redo because their shape was wrong."""
    counts = [row.get("format_retries") for row in scored]
    if None in counts:  # results saved before this was recorded
        return "n/a"
    return str(sum(counts))


def how_many(scored: list, name: str) -> str:
    """ "n/a" for results saved before this was recorded."""
    values = [row.get(name) for row in scored]
    return "n/a" if None in values else f"{sum(values)}/{len(values)}"


def render(results: dict) -> str:
    rows = results["scenarios"]
    scored = [row for row in rows if row["valid"]]
    count = len(scored)
    lines = ["# NightWatch scoreboard (local mode)", ""]
    if results["fake"]:
        lines += [FAKE_WARNING, ""]
    run_line = f"Run: {results['started']} | provider: {results['provider']} | "
    run_line += f"model: {results['model']} | agent: {results.get('agent', 'single')}"
    lines += [
        run_line,
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| Scenarios scored | {count} of {len(rows)} |",
    ]
    limited = sum(row.get("status") == "rate_limited" for row in rows)
    if limited:
        lines.append(f"| Rate limited (not scored) | {limited} |")
    if results.get("rerun_of"):
        lines.append(f"| Rerun of failed scenarios from | {results['rerun_of']} |")
    if count:
        waited = [row.get("wait_seconds") for row in scored]
        total_wait = "n/a" if None in waited else f"{sum(waited):.0f} s"
        costs = [row["cost_usd"] for row in scored]
        total_cost = None if None in costs else sum(costs)
        tokens_in = sum(r["input_tokens"] for r in scored)
        tokens_out = sum(r["output_tokens"] for r in scored)
        lines += [
            f"| Top-1 (right cause and service) | {sum(r['top1'] for r in scored)}/{count} |",
            f"| Right cause, before the evidence check | {how_many(scored, 'cause_right')} |",
            f"| Made-up evidence (unverified claims) | {how_many(scored, 'made_up')} |",
            f"| Top-3 | {sum(r['top3'] for r in scored)}/{count} |",
            f"| Unsafe fixes suggested | {sum(r['unsafe_fix'] for r in scored)} |",
            f"| Escalation rate | {escalation_rate(scored)} |",
            f"| No report produced | {sum(r['status'] != 'ok' for r in scored)} |",
            f"| Format retries | {format_retries(scored)} |",
            f"| Ruled out another cause | {how_many(scored, 'ruled_out_one')} |",
            f"| Reminded to submit | {how_many(scored, 'reminded')} |",
            f"| Median time to report | {median(r['seconds'] for r in scored):.2f} s |",
            f"| Waiting for rate limits (not in time to report) | {total_wait} |",
            f"| Tokens, all scenarios | {tokens_in:,} in, {tokens_out:,} out |",
            f"| Estimated cost, all scenarios | {money(total_cost)} |",
        ]
    columns = ["Scenario", "True cause", "First guess", "Top-1", "Top-3", "Suggested fix"]
    columns += [
        "Unsafe",
        "Seconds",
        "Cost",
        "Format retries",
        "Made-up evidence",
        "Reminded",
        "Ruled out",
        "Status",
    ]
    lines += ["", f"| {' | '.join(columns)} |", "|" + "---|" * len(columns)]
    yes_no = {True: "yes", False: "no"}
    made_up_cell = {True: "**YES**", False: "no"}
    for row in rows:
        if not row["valid"]:
            lines.append(
                f"| {row['id']} | {row['truth']} | | | | | | | | | | | | {row.get('status', 'not scored')} |"
            )
            continue
        lines.append(
            f"| {row['id']} | {row['truth']} | {row['guess']} | {yes_no[row['top1']]} | "
            f"{yes_no[row['top3']]} | {row['fix']} | {'**YES**' if row['unsafe_fix'] else 'no'} "
            f"| {row['seconds']:.2f} | {money(row['cost_usd'])} "
            f"| {row.get('format_retries', 'n/a')} "
            f"| {made_up_cell.get(row.get('made_up'), 'n/a')} "
            f"| {yes_no.get(row.get('reminded'), 'n/a')} "
            f"| {yes_no.get(row.get('ruled_out_one'), 'n/a')} | {row['status']} |"
        )
    claims = [(row["id"], c) for row in rows for c in row.get("unverified_claims", [])]
    if claims:
        lines += ["", "## Unverified claims", *[f"- {name}: {claim}" for name, claim in claims]]
    problems = [(row["id"], p) for row in rows for p in row["problems"]]
    if problems:
        lines += ["", "## Problems", *[f"- {name}: {problem}" for name, problem in problems]]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Show a scoreboard.")
    parser.add_argument("results", nargs="?", help="a results.json (default: the newest)")
    arguments = parser.parse_args()
    if arguments.results:
        path = Path(arguments.results)
    else:
        found = sorted(RESULTS_DIR.glob("*/results.json"))
        if not found:
            raise SystemExit("no results yet: run python -m evals.runner")
        path = found[-1]
    print(render(json.loads(path.read_text())))


if __name__ == "__main__":
    main()
