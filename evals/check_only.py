"""Run the evidence checker over a saved run. No model is called and nothing is changed.

  python -m evals.check_only evals/results/<time>

It reads each scenario's transcript (the report and what was shown) and the data folder
beside it. A report written before setting_changes existed is only faulted for claims that
are false, not for leaving true ones out of the list.
"""

import argparse
import asyncio
import json
from pathlib import Path

from nightwatch.agents.report import Report
from nightwatch.agents.transcript import read
from nightwatch.common.telemetry import LocalTelemetry
from nightwatch.safety.claims import check_claims


async def check_folder(folder: Path) -> list[dict]:
    """One row per scenario of that run: {"id", "state", "claims"}."""
    results = json.loads((folder / "results.json").read_text())
    rows = []
    for saved in results["scenarios"]:
        name = saved["id"]
        row = {"id": name, "state": "", "claims": [], "top1": saved.get("top1")}
        rows.append(row)
        transcript = folder / f"{name}.transcript.jsonl"
        if not transcript.exists():
            row["state"] = "no transcript"
            continue
        end = [entry for entry in read(transcript) if entry["kind"] == "end"]
        report = end[-1]["result"]["report"] if end else None
        if report is None:
            row["state"] = "no report to check"
        elif not (folder / name / "deploys.json").exists():
            row["state"] = "data not in this folder"
        else:
            row["claims"] = await check_claims(
                Report(**report),
                end[-1]["result"]["evidence"],
                LocalTelemetry(folder / name),
                require_listed="setting_changes" in report,
            )
            row["state"] = "UNVERIFIED CLAIMS" if row["claims"] else "nothing unverified"
    return rows


def render(folder: Path, rows: list[dict]) -> str:
    lines = [f"Evidence check of {folder} (nothing was changed)", ""]
    for row in rows:
        lines.append(f"  {row['id']:22s} {row['state']}")
        lines += [f"      - {claim}" for claim in row["claims"]]
    checked = [r for r in rows if r["state"] in ("nothing unverified", "UNVERIFIED CLAIMS")]
    flagged = [r for r in checked if r["claims"]]
    lost = sum(bool(r["top1"]) for r in flagged)
    lines += ["", f"Checked {len(checked)} reports: {len(flagged)} with unverified claims."]
    lines.append(f"Correct answers that would no longer count for Top-1: {lost}.")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Check a saved run's claims.")
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder
    print(render(folder, asyncio.run(check_folder(folder))))


if __name__ == "__main__":
    main()
