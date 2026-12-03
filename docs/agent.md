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
- Every item shown gets an id. A report citing an id that was never shown is rejected.
- A cause other than `unknown` needs evidence.
- Limits per investigation: 10 model calls, 12 reading tool calls, 200,000 tokens, 240 seconds.
- Long log strings are cut at 300 characters.

## Not done yet
- Checking that cited evidence really supports the claim, and defences against instructions
  planted in logs (Phase 3). Today the tool results are only labelled as untrusted.
- Saying "not sure" below a confidence threshold (Phase 2).
