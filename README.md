# NightWatch

**An AI on-call engineer for AI apps.** When a live AI app breaks, NightWatch reads its logs,
metrics and deploys, names the root cause with evidence, suggests a fix for a human to decide
on, and writes the incident report. Code, not the model, then checks the report's claims.

> The scored results are from **one agent in local mode**: a laptop with simulated services.
> NightWatch has also investigated [live on AWS Lambda](#deployed-on-aws), three times (see
> the measured results there). The several-agent mode and the approved fixes are
> **built and tested with fakes, not yet run live or measured**. NightWatch never changes
> anything without a person typing `yes`. Numbers here are only ones measured on the chaos-lab
> scenarios in `chaos/`.

## What it does
- On AWS, a CloudWatch alarm starts an investigation and the report arrives by email
  (run live twice; see [Deployed on AWS](#deployed-on-aws)).
- One agent, or three specialists (logs, metrics, "what changed?") and a report writer, with
  read-only tools and hard limits on calls, tokens and time.
- Ten repeatable failures, each with its true cause written down first. Some are AI-specific:
  model provider outage, oversized model context, prompt regression.
- An [evidence checker](docs/evals-and-guardrails.md#the-evidence-checker): cited ids and
  claimed setting changes are verified against the data, and a report with an unverified claim
  does not count as correct.
- Each report must name another cause it ruled out.
- Two fixes, rollback and scale up, each run by a person from the command line.
- A full transcript of every investigation, and a script that turns one into an HTML page.

## Architecture
```mermaid
flowchart TB
    A[CloudWatch alarm] --> S1[SNS nightwatch-alerts] --> L["Lambda nightwatch<br/>role: nightwatch-investigator"]
    L --> I{NIGHTWATCH_AGENT}
    I -->|single| N[one investigator agent]
    I -->|multi| P["logs, metrics, changes agents<br/>in parallel"] --> W[report writer]
    F["Telemetry: logs, metrics, versions<br/>hides the lab, masks secrets"] --> N
    F --> P
    N --> C["Evidence checker<br/>(plain code)"]
    W --> C
    C --> S2[SNS nightwatch-reports] --> H([a person reads the email])
    H -->|"python -m nightwatch.remediate, types yes"| M["MCP server, 3 tools<br/>role: nightwatch-remediator"]
    M --> APP["transactions and supportloop<br/>(Lambda, alias live)"]
    APP --> F
```
The models see data only through `Telemetry`. No agent has a tool that changes anything, and no
agent is connected to the MCP server. In `local` mode the same agents read files written by the
chaos lab, and the eval runner scores their reports.

## Deployed on AWS
Region `ap-southeast-2`. Deployed by hand with [the guide](docs/aws.md).

| What | State |
|---|---|
| `supportloop` (stand-in) and `transactions` on Lambda | deployed |
| Private, signed calls from `supportloop` to `transactions` | worked live |
| Investigator role cannot list or change the apps | shown live: `AccessDenied` on `lambda:ListFunctions` |
| Budget alert | set |
| CloudWatch alarm → email | set up |
| Automatic investigation: alarm → `nightwatch` Lambda → report email | **run live**, twice (below) |
| Approved rollback or scale up with `nightwatch-remediator` | built, **not yet run live** |

**The investigator role is not purely read-only.** Besides reading the apps' logs, metrics and
versions, it can read the `/nightwatch/*` parameters, **including the model API keys**, write
NightWatch's own logs, and publish to the `nightwatch-reports` topic. It still cannot change an
app or read the apps' parameters. A 2-minute walk-through is in
[the demo script](docs/demo-script.md).

Measured results on AWS (each is one run, not a rate):

| Run | Result |
|---|---|
| `tx-memory-leak`, agent run from a laptop against AWS | Correct: `memory_leak_in_code`, 87%. Ruled out `connection_pool_too_small`. Escalated. |
| First automatic run (alarm → Lambda), 2026-12-05 13:45 UTC, Groq `openai/gpt-oss-120b` | Correct: `failing_dependency`, 92%. Ruled out `connection_pool_too_small`. Escalated. 0 unverified claims. The report email failed: the reports topic had not been created yet (since fixed). |
| Second automatic run, 13:58 UTC, Gemini | The email arrived, but the report said "No conclusion: time_limit". Cause: the model library's own retries were counted as working time. Fixed in code (our own retries now count as waiting); **not yet re-measured**. |

## Try it locally (free: uses a fake model)
```bash
uv venv .venv && source .venv/bin/activate
uv pip install -e ".[dev,groq,transactions,supportloop]"
pytest                      # about 3 minutes: it starts the real services
python -m evals.runner      # ten failures, investigated and scored
python -m evals.runner --agent multi
python scripts/report_page.py evals/results/<time>/tx-bad-currency.transcript.jsonl
```
The fake model is a few fixed rules. Its scores test the machinery and are **not results**.

More: [chaos lab](chaos/README.md), [agent](docs/agent.md), [evals](evals/README.md),
[telemetry](docs/telemetry.md), [language model setting](docs/llm.md), [AWS deploy guide](docs/aws.md).

## Layout
| Folder | What's in it |
|---|---|
| `services/` | The apps being watched: SupportLoop (a banking support chatbot) and a small `transactions` API |
| `nightwatch/` | The agents, tools, telemetry, evidence checker, the Lambda handler and approved fixes |
| `chaos/` | Repeatable failure scenarios, each with a known true root cause |
| `evals/` | Eval runner, scoreboard and the check-only mode |
| `scripts/` | The HTML report page |
| `infra/` | AWS access policies and GCP setup scripts |
| `docs/` | Build plan, eval and guardrail design, results |

## Results
Every real run so far: `openai/gpt-oss-120b` on Groq, local mode, 10 scenarios.
Details: [4 December](docs/results/2026-12-04-groq-local.md)
([failures](docs/results/2026-12-04-failure-analysis.md)),
[5 December](docs/results/2026-12-05-groq-local.md).

| Measure | 4 Dec | 5 Dec, original | 5 Dec, two rerun |
|---|---|---|---|
| Right cause and service (first guess) | 8/10 | 6/9 | 8/10 |
| Unsafe fixes suggested | 2 | 0 | 0 |
| Escalated to a person | 2/10 | 2/9 | 4/10 |
| No report produced | 0 | 2 | 1 |
| Median time to report, without rate-limit waiting | 4.4 s | 4.9 s | 5.4 s |
| Estimated cost for the run | $0.04 | $0.05 | $0.05 |

On 5 December a clock fault on the laptop damaged the data of two scenarios (one was not
scored, one was). The last column replaces those two with a rerun.

**How much this varies.** The instructions and services were the same on both days, yet:

| Scenario | 4 Dec | 5 Dec |
|---|---|---|
| `tx-slow-database` | wrong cause, unsafe fix | right |
| `sl-context-too-big` | right | no report |
| `sl-dependency-down` | wrong cause, unsafe fix | wrong service, safe fix |
| `tx-memory-leak` | right | no report on damaged data, right on rerun |

The other six were right every time they were scored. The same 8/10 on both days hides
different mistakes. Each scenario has only one or two samples, so none of this is a reliable
rate. Top-3 is not shown: the agent only ever gave one guess.

The evidence checker, run on the 5 December reports, found **no** unverified claim among 9
reports.

### First live AWS run
**One scenario, one run, correct.** On 2026-12-05 `tx-memory-leak` was run against the
`transactions` service on AWS Lambda, and the agent then read the real CloudWatch logs and
metrics and the Lambda versions ([details](docs/results/2026-12-05-groq-local.md#first-live-aws-run),
[report page](docs/results/2026-12-05-aws-tx-memory-leak.html), download to view).

| | |
|---|---|
| Cause named | `memory_leak_in_code` in `transactions` (right), 87% |
| Ruled out | `connection_pool_too_small` |
| Suggested fix | escalate (on the safe list) |
| Unverified claims | none found |
| Time to report, without rate-limit waiting | 15.6 s (plus 114 s of waiting) |

A single run of one of the clearer scenarios. It shows the AWS path works; it is not a rate.

### After the fixes
**Not measured yet.** The evidence checker, the one-time reminder and the ruled-out
alternative were added after the local runs above. With a real model they have run only in the
one AWS investigation.
That run will also wait up to 300 s per scenario for the rate limit, against 180 s before, so
fewer scenarios may go unreported or unscored for that reason alone.

| Measure | 5 Dec baseline | After the fixes |
|---|---|---|
| Right cause and service (first guess) | 8/10 | _pending_ |
| Right cause, before the evidence check | 8/10 | _pending_ |
| Reports with made-up evidence | 0/9 | _pending_ |
| Ruled out another cause | not asked | _pending_ |
| No report produced | 1 | _pending_ |
| Reminded to submit | not built | _pending_ |
| Unsafe fixes suggested | 0 | _pending_ |

### Single vs multi-agent
**Not measured yet.** To be run on the same ten scenarios with the same model
(`gemini-3.8-flash`).

| Measure | Single | Multi |
|---|---|---|
| Right cause and service (first guess) | _pending_ | _pending_ |
| Reports with made-up evidence | _pending_ | _pending_ |
| Unsafe fixes suggested | _pending_ | _pending_ |
| No report produced | _pending_ | _pending_ |
| Median time to report | _pending_ | _pending_ |
| Tokens, all scenarios | _pending_ | _pending_ |
| Estimated cost for the run | _pending_ | _pending_ |

## Known limitations

### Lab
- `transactions` is a demo service: made-up banking data, a simulated "database" and no login.
- `supportloop` is currently a stand-in, not the real SupportLoop: word-matching search,
  made-up bank articles and a fake model with invented prices. Its token, cost and latency
  numbers are simulated.
- `supportloop` takes the customer id from the request; a real bank would take it from the
  login.
- The chaos failures are simpler and cleaner than real production failures. Each breaks one
  thing, the traffic is small and the healthy period is moved into the past by the runner.
- Ten scenarios is a small set, and they were written by the same author as the agent.
- **Guardrail fixes are measured on the same development scenarios** that prompted them. There
  is no held-out set, so improvement here would not show they generalise.
- Only one real model has run (Groq).
- In `local` mode, runtime failure switches change one instance only. On AWS they are shared
  through Parameter Store.
- **Clock jumps on WSL can corrupt lab data.** Local runs with a jump or a clearly wrong
  request count are left unscored, and some tests fail until rerun. A slow drift without a
  step is not noticed.

### Checker
- It verifies that cited evidence exists and that claimed setting changes are true,
  **not that the evidence supports the conclusion**. Taking a symptom for the cause passes.
- **It does not read the model's thinking**, only the final report. In multi-agent mode it
  does not check the specialists' findings either.
- Its text check goes by wording and has
  [blind spots](docs/evals-and-guardrails.md#known-limitations-blind-spots).
- Secrets are masked in logs by their shape; one with no known shape and nothing naming it
  gets through.
- Nothing defends against instructions planted in logs beyond labelling log text as untrusted.
- The agent does not say "not sure" below a confidence level.

### Cloud
- Only three investigations have run on AWS, so most scenarios have not been tried there.
  Amazon Bedrock is not supported.
- One model request has no time limit of its own: a request that hangs uses up the whole
  investigation time limit.
- On AWS, `tx-pool-too-small` is staged: every request makes 8 queries at once, because one
  Lambda copy serves one request at a time.
- Only ERROR log lines raise an alarm. A fault that logs only warnings starts nothing.
- Every alarm starts its own investigation: one fault in two services means two reports, and a
  flapping alarm calls the model each time. A failed investigation is not retried.
- `rollback` goes to the version published just before the live one, which is not always the
  last healthy one. The command lists what will change before asking.
- The check after a fix is `/health`, which only shows that the app answers.
- IAM cannot limit which settings the remediator role may change; only the code does.
- GCP backend (written, not deployed): tested against fakes only; Cloud Run's own request
  counts would include health checks and lab calls.

## Roadmap
Built, waiting for numbers: the several-agent mode (not yet measured), the approved fixes (not
yet run live) and the Gemini retry fix (not yet re-measured on AWS).

Not built:

**Investigation**
- A2A between separate services: the agents run in one process.
- A confidence threshold with "not sure, here is what I checked", and a calibration chart.
- AI health checks: grounding, cost spikes, slow model, retrieval drop.
- Memory of past incidents.
- A cheaper model for sorting logs, a stronger one for the conclusion.
- 25-30 scenarios, with a held-out set written by someone who has not seen the fixes.

**Acting and safety**
- Defences against instructions planted in logs, with scenarios that plant them.
- The fix proposed as a GitHub pull request.
- A web page with an approve or reject button.

**Cloud**
- Run and score all the scenarios on AWS ([deploy guide](docs/aws.md)).
- The real SupportLoop in place of the stand-in. **Before that**, choose a model provider for
  NightWatch other than Groq, which SupportLoop uses ([details](docs/llm.md)).
