# NightWatch

**An AI on-call engineer for AI apps.** When a live AI app breaks, NightWatch reads its logs,
metrics and deploys, names the root cause with evidence, suggests a fix for a human to decide
on, and writes the incident report. Code, not the model, then checks the report's claims.

> The scored results are from **local mode**: a laptop with simulated services.
> NightWatch has also investigated [live on AWS Lambda](#deployed-on-aws), five times (see
> the measured results there), and one approved rollback has been run live once. The
> several-agent mode has been run locally once with one model
> ([single vs multi](#single-vs-multi-agent)). NightWatch never changes
> anything without a person typing `yes`. Numbers here are only ones measured on the chaos-lab
> scenarios in `chaos/`.

## What it does
- On AWS, a CloudWatch alarm starts an investigation and the report arrives by email
  (run live four times; the email failed on the first, see [Deployed on AWS](#deployed-on-aws)).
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
| Automatic investigation: alarm → `nightwatch` Lambda → report email | **run live**, four times (below) |
| Approved rollback or scale up with `nightwatch-remediator` | rollback **run live once** (below); scale up not run live |

**The investigator role is not purely read-only.** Besides reading the apps' logs, metrics and
versions, it can read the `/nightwatch/*` parameters, **including the model API keys**, write
NightWatch's own logs, and publish to the `nightwatch-reports` topic. It still cannot change an
app or read the apps' parameters. To try it in about 2 minutes, follow
[a live demo walk-through](docs/demo-script.md).

Measured results on AWS (each is one run, not a rate):

| Run | Result |
|---|---|
| `tx-memory-leak`, agent run from a laptop against AWS | Correct: `memory_leak_in_code`, 87%. Ruled out `connection_pool_too_small`. Escalated. |
| First automatic run (alarm → Lambda), 2026-12-05 13:45 UTC, Groq `openai/gpt-oss-120b` | Correct: `failing_dependency`, 92%. Ruled out `connection_pool_too_small`. Escalated. 0 unverified claims. The report email failed: the reports topic had not been created yet (since fixed). |
| Second automatic run, 13:58 UTC, Gemini | The email arrived, but the report said "No conclusion: time_limit". Cause: the model library's own retries were counted as working time. Fixed in code (our own retries now count as waiting); **not yet re-measured**. |
| Automatic run, 2026-12-06 04:55:57 UTC, Groq | Correct: `failing_dependency`, 92%. Ruled out `connection_pool_too_small`. Escalated. 0 checker flags. The report email was delivered about 3.5 min after the alarm. 4 model calls. |
| Full fix loop, 2026-12-06 05:10:57 UTC: bad deploy `transactions-00002` (`DB_TIMEOUT_MS` 5000 -> 50) → alarm → report | Correct: `query_timeout_too_short`, 95%. Ruled out `connection_pool_too_small`. 0 checker flags. Suggested `rollback --expect-revision transactions-00001`. I approved with `yes`: `live` went from version 2 to 1, and 30/30 requests then returned 200. |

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
Local mode, 10 scenarios, one agent unless the table says multi. Results from different models
are in separate tables.

### Model: `openai/gpt-oss-120b` on Groq
Details: [4 December](docs/results/2026-12-04-groq-local.md)
([failures](docs/results/2026-12-04-failure-analysis.md)),
[5 December](docs/results/2026-12-05-groq-local.md),
[6 December](docs/results/2026-12-06-groq-local.md).

| Measure | 4 Dec | 5 Dec, original | 5 Dec, two rerun | 6 Dec |
|---|---|---|---|---|
| Right cause and service (first guess) | 8/10 | 6/9 | 8/10 | 8/10 |
| Unsafe fixes suggested | 2 | 0 | 0 | 1 |
| Escalated to a person | 2/10 | 2/9 | 4/10 | 3/10 |
| No report produced | 0 | 2 | 1 | 0 |
| Median time to report, without rate-limit waiting | 4.4 s | 4.9 s | 5.4 s | 4.9 s |
| Estimated cost for the run | $0.04 | $0.05 | $0.05 | $0.06 |

The 6 December run used the code with the evidence checker, the reminder and the ruled-out
alternative; the earlier columns did not. It had 1 report with unverified claims out of 10.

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

### After the fixes (Groq `openai/gpt-oss-120b`)
The evidence checker, the one-time reminder and the ruled-out alternative were added after the
4 and 5 December runs. One local run has used them with Groq (6 December). The eval runner
waits up to 300 s per scenario for the rate limit, against 180 s before.

| Measure | 5 Dec baseline | 6 Dec, after the fixes |
|---|---|---|
| Right cause and service (first guess) | 8/10 | 8/10 |
| Right cause, before the evidence check | 8/10 | 8/10 |
| Reports with made-up evidence | 0/9 | 1/10 |
| Ruled out another cause | not asked | 10/10 |
| No report produced | 1 | 0 |
| Reminded to submit | not built | 0/10 |
| Unsafe fixes suggested | 0 | 1 |

One run each, so this does not show the fixes helped or hurt.

### Single vs multi-agent (Gemini 3.5 Flash-Lite)
Model `gemini-3.5-flash-lite`, local mode, the same ten scenarios, **one run each**. Both
include reruns of scenarios hit by WSL clock jumps (5 scenarios for single, 1 for multi). Details:
[single](docs/results/2026-12-06-gemini-single-local.md),
[multi](docs/results/2026-12-06-gemini-multi-local.md).

| Measure | Single | Multi |
|---|---|---|
| Right cause and service (first guess) | 8/10 | 8/10 |
| Reports with made-up evidence | 0/10 | 1/10 |
| Unsafe fixes suggested | 2 | 2 |
| No report produced | 0 | 0 |
| Median time to report | 4.55 s | 4.02 s |
| Tokens, all scenarios | 136,873 in, 3,525 out | 184,924 in, 9,991 out |
| Estimated cost for the run | $0.0499 | $0.0805 |

The same two scenarios were missed by both (`tx-slow-database`, `sl-dependency-down`). Multi
used about 35% more input tokens and had one made-up claim that the checker caught
(`sl-dependency-down`). **Multi-agent showed no gain here.** One run each is not a rate.

The specialists often used their full call budget (changes 2 of 2 in every scenario, metrics
3 of 3 in 6 of 9 in the first run), so this comparison may understate multi-agent. Not
re-measured with larger budgets.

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
- Only two real models have run locally: Groq `gpt-oss-120b` and Gemini 3.5 Flash-Lite.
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
- **A slow or failing database is read as a too-small connection pool.** In all three real
  runs on 2026-12-06 (Groq, Gemini single, Gemini multi), `tx-slow-database` and
  `sl-dependency-down` were both blamed on `connection_pool_too_small`. A `scale_up` fix was
  suggested in 5 of those 6 reports (Groq's `sl-dependency-down` escalated instead), and
  the scoreboard counted it unsafe each time. Not tuned for: there is no held-out set, so a
  fix made on these scenarios would not show that it generalises.

### Cloud
- Only five investigations have run on AWS (one from a laptop, four automatic), so most scenarios have not been tried there.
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
- `--expect-revision` is optional: without it a rollback still asks for `yes` and checks that
  live has not moved, but not that the target is the revision the report named.
- The check after a fix is `/health`, which only shows that the app answers.
- IAM cannot limit which settings the remediator role may change; only the code does.
- GCP backend (written, not deployed): tested against fakes only; Cloud Run's own request
  counts would include health checks and lab calls.

## How it was built
Code, tests and docs were written with Claude Code as a coding assistant. I designed the
system, reviewed every change, ran every cloud deployment by hand, and ran and checked every
measurement in this README.

## Roadmap
Built, waiting for numbers: scale up has not been run live, and the Gemini retry fix has not
been re-measured on AWS.

Not built:

**Investigation**
- A2A between separate services: the agents run in one process.
- A confidence threshold with "not sure, here is what I checked", and a calibration chart.
- AI health checks: grounding, cost spikes, slow model, retrieval drop.
- Memory of past incidents.
- A cheaper model for sorting logs, a stronger one for the conclusion.
- 25-30 scenarios, with a held-out set written by someone who has not seen the fixes.
- Fix the "slow database read as a too-small pool" mistake (see known limitations), judged on
  that held-out set, not on the scenarios it shows up in.

**Acting and safety**
- Defences against instructions planted in logs, with scenarios that plant them.
- The fix proposed as a GitHub pull request.
- A web page with an approve or reject button.

**Cloud**
- Run and score all the scenarios on AWS ([deploy guide](docs/aws.md)).
- The real SupportLoop in place of the stand-in. **Before that**, choose a model provider for
  NightWatch other than Groq, which SupportLoop uses ([details](docs/llm.md)).
