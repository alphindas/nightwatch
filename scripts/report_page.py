"""Turn one investigation's transcript into one static HTML page.

  python scripts/report_page.py evals/results/<time>/<scenario>.transcript.jsonl
  python scripts/report_page.py <transcript> --out page.html

The page shows what was checked, the evidence with its ids, the ruled-out cause, the
suggested fix and any flags. Everything comes from the transcript, which holds the report.
It makes no network calls, and neither does the page: no scripts, links or outside files.
Text from the apps and the model is escaped.
"""

import argparse
import json
from html import escape
from pathlib import Path

from nightwatch.agents.evidence_groups import group_evidence

STYLE = """
body{font:16px/1.5 system-ui,sans-serif;max-width:52rem;margin:2rem auto;padding:0 1rem;
color:#1d2430;background:#fff}
h1{font-size:1.5rem}h2{font-size:1.1rem;margin-top:2rem;border-bottom:1px solid #d8dde6}
code,pre{font-family:ui-monospace,monospace;font-size:.85rem}
pre{white-space:pre-wrap;word-break:break-word;background:#f4f6f9;padding:.5rem;margin:.25rem 0}
table{border-collapse:collapse;width:100%}td,th{border:1px solid #d8dde6;padding:.35rem .5rem;
text-align:left;vertical-align:top;word-break:break-word}
.flag{border:2px solid #b42318;background:#fef3f2;padding:.25rem 1rem}
.note{color:#5b6472}
@media(prefers-color-scheme:dark){body{color:#e6e9ee;background:#14171c}pre{background:#1f242c}
td,th,h2{border-color:#39414d}.flag{background:#2d1614}.note{color:#9aa4b2}}
"""


def text(value) -> str:
    return escape(str(value))


def steps(entries: list[dict]) -> list[dict]:
    """Each tool call in order, with what came back."""
    calls, by_id = [], {}
    for entry in entries:
        for part in entry.get("parts", []):
            if "function_call" in part:
                call = part["function_call"]
                step = {"name": call["name"], "args": call.get("args", {}), "reply": None}
                calls.append(step)
                by_id[call.get("id")] = step
            if "function_response" in part:
                response = part["function_response"]
                if response.get("id") in by_id:
                    by_id[response["id"]]["reply"] = response.get("response")
        if entry["kind"] == "reminder":
            calls.append({"name": "(reminded to submit the report)", "args": {}, "reply": None})
    return calls


def summary(reply) -> str:
    if reply is None:
        return ""
    if "error" in reply:
        return f"refused: {reply['error']}"
    results = reply.get("results")
    if results is None:
        return str(reply.get("status", ""))
    if isinstance(results, dict):  # a metric
        return f"{results.get('id')}: {len(results.get('points', []))} points"
    ids = [item["id"] for item in results]
    return f"{len(ids)} results" + (f": {ids[0]} to {ids[-1]}" if ids else "")


def flags(result: dict) -> list[str]:
    found = list(result.get("unverified_claims", []))
    if result.get("claim_check_error"):
        found.append(f"the claims could not be checked: {result['claim_check_error']}")
    if result.get("alternative_problem"):
        found.append(f"no alternative cause was ruled out: {result['alternative_problem']}")
    return found


def report_sections(result: dict) -> list[str]:
    report, evidence = result.get("report"), result.get("evidence", {})
    if report is None:
        return [
            (
                f"<h2>No report</h2><p>The investigation ended with <code>{text(result['status'])}"
                "</code>.</p>"
            )
        ]
    html = []
    if "unverified_claims" not in result:
        html.append(
            '<p class="note">This run was made before reports were checked, so the '
            "absence of flags means nothing.</p>"
        )
    elif found := flags(result):
        items = "".join(f"<li>{text(f)}</li>" for f in found)
        html.append(f'<div class="flag"><h2>Flags</h2><ul>{items}</ul></div>')
    else:
        html.append(
            "<p>The checker found nothing unverified. It does not check that the "
            "evidence supports the conclusion.</p>"
        )
    for number, guess in enumerate(report["guesses"]):
        title = "Cause" if number == 0 else "Also considered"
        html.append(
            f"<h2>{title}</h2><p><b>{text(guess['category'])}</b> in "
            f"<code>{text(guess['service'])}</code> "
            f"(the model's own confidence: {guess['confidence']:.0%})</p>"
            f"<p>{text(guess['explanation'])}</p>"
        )
    rows = "".join(
        f"<tr><td><code>{text(' '.join(ids))}</code></td><td><code>{text(what)}</code></td></tr>"
        for ids, what in group_evidence(report["evidence_ids"], evidence)
    )
    html.append(
        f"<h2>Evidence cited</h2><table><tr><th>Id</th><th>What it is</th></tr>{rows}</table>"
    )
    html.append("<h2>Ruled out</h2>")
    others = report.get("ruled_out", [])
    if not others:
        html.append('<p class="note">None recorded.</p>')
    for other in others:
        cited = " ".join(other["evidence_ids"])
        html.append(
            f"<p><b>{text(other['category'])}</b> in <code>{text(other['service'])}</code>: "
            f"{text(other['reason'])} <code>{text(cited)}</code></p>"
        )
    fix = report["fix"]
    target = " ".join(p for p in (fix["service"], fix["revision"]) if p)
    html.append(
        "<h2>Suggested fix (needs human approval; nothing has been changed)</h2>"
        f"<p><b>{text(fix['action'])}</b> {text(target)}</p><p>{text(fix['reason'])}</p>"
    )
    return html


def page(entries: list[dict]) -> str:
    by_kind = {entry["kind"]: entry for entry in entries}
    start, end = by_kind["start"], by_kind.get("end")
    alert = start["alert"]
    result = end["result"] if end else {"status": "the run did not finish"}
    html = [
        f"<h1>Incident report: {text(alert['service'])}</h1>",
        (
            f"<p><b>Alert</b> ({text(alert['time'][:16].replace('T', ' '))} UTC): "
            f"{text(alert['summary'])}</p>"
        ),
        f'<p class="note">Model: {text(start["model"])}</p>',
        *report_sections(result),
        "<h2>What was checked</h2><ol>",
    ]
    for step in steps(entries):
        args = "" if step["name"] == "submit_report" else json.dumps(step["args"])
        html.append(
            f"<li><code>{text(step['name'])} {text(args)}</code><br>"
            f'<span class="note">{text(summary(step["reply"]))}</span></li>'
        )
    html.append("</ol>")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>NightWatch: {text(alert['service'])}</title><style>{STYLE}</style></head>"
        f"<body>{''.join(html)}</body></html>\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Make an HTML page from a transcript.")
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--out", type=Path, help="default: beside the transcript, .html")
    arguments = parser.parse_args()
    lines = arguments.transcript.read_text().splitlines()
    out = arguments.out or arguments.transcript.with_suffix(".html")
    out.write_text(page([json.loads(line) for line in lines]))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
