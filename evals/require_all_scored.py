"""For CI: fail unless the newest run scored every scenario and each produced a report.

The runner itself finishes normally when a scenario could not be scored, and records why.
"""

import json
import sys

from . import scoreboard


def problems(results: dict) -> list[str]:
    rows = results["scenarios"]
    found = [
        f"{name}: not run" for name in results["planned"] if name not in {r["id"] for r in rows}
    ]
    for row in rows:
        if not row["valid"]:
            found.append(f"{row['id']}: not scored: {'; '.join(row['problems'])}")
        elif row["status"] != "ok":
            found.append(f"{row['id']}: no report ({row['status']})")
    return found


def main() -> int:
    runs = sorted(scoreboard.RESULTS_DIR.glob("*/results.json"))
    if not runs:
        print("no results to check")
        return 1
    found = problems(json.loads(runs[-1].read_text()))
    print("\n".join(found) or "every scenario was scored and has a report")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
