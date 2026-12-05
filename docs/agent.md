# The single agent

Code: `nightwatch/agents/`. One Google ADK agent gets an alert, investigates, and writes an
incident report: cause, evidence, confidence and a suggested fix.

```bash
python -m chaos.runner tx-query-timeout      # make some data
python -m nightwatch.agents.single_agent --service transactions \
  --summary "Many requests to transactions are failing." \
  --data-dir evals/results/runs/<time>/tx-query-timeout
```
This uses a **fake model** and costs nothing. `--real-llm` uses the model from `LLM_PROVIDER`
and costs money.

## What it can do
| Tool | What it does |
|---|---|
| `get_logs` | newest log lines before the alert, filtered by severity or text |
| `get_metric` | one number per minute |
| `get_deploys` | recent revisions and what each one changed |
| `submit_report` | hand in the report; checked by code |

It can read only `transactions` and `supportloop`. It cannot change anything. A suggested fix is text for a person to decide on.

## Enforced by code, not by the prompt
- Tools read only through `Telemetry`, which hides the chaos lab. A test captures everything
  sent to the model and fails if it mentions the lab.
- Every item shown gets an id. A report whose `evidence_ids` has one that was never shown is
  rejected and goes back to the model. Ids never shown that are written in the text, or in
  `ruled_out`, are flagged by the evidence checker instead (not sent back).
- A cause other than `unknown` needs evidence.
- If the model ends with a written answer instead of calling `submit_report`, it is reminded
  once. The text itself is never accepted as a report. The reminder counts within the cap on
  model calls and is shown on the scoreboard.
- Limits per investigation: 10 model calls, 12 reading tool calls, 200,000 tokens, 240 seconds.
- Long log strings are cut at 300 characters.
- Anything that looks like a secret in a log line, a setting or a saved error message is
  replaced by `(hidden)` (`nightwatch/common/masking.py`): known key shapes, long hex strings,
  values next to words like "token" or "password", and fields with such names. This goes by
  shape, so a secret with no known shape and no such word next to it gets through. Long hex
  strings that are not secrets are hidden too.

## Transcripts
Every run from the eval runner or the command line saves what happened, one JSON object per
line (`nightwatch/agents/transcript.py`): the instruction and tools the model was shown, each
reply with its tool calls and any thinking the provider returns, each tool result, errors from
the model call, and the final result. Lines are written as they happen, so a run that crashes
keeps them. Saving changes nothing the agent is sent.

The eval runner puts them beside the reports; the command above writes to
`evals/results/transcripts/`. Both are not committed: they hold log lines and settings from the
apps. To read one run, one line for each thing said:

```bash
python -c 'import sys
from nightwatch.agents.transcript import read
for entry in read(sys.argv[1]):
    for part in entry.get("parts") or [entry]:
        print(entry["kind"], str(part)[:200])' <file>
```

Limits: a request that is sent again after a rate limit is recorded once, and only the total
time waited is kept.

## Not done yet
- Checking that real, cited evidence actually supports the claim, and defences against instructions
  planted in logs (Phase 3). Today the tool results are only labelled as untrusted.
- Saying "not sure" below a confidence threshold (Phase 2).
