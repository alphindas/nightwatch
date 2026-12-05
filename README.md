# NightWatch

**An AI on-call engineer for AI apps.** When a live AI app breaks, NightWatch reads its logs,
metrics and deploys, names the root cause with evidence, suggests a fix for a human to decide
on, and writes the incident report. Code, not the model, then checks the report's claims.

> **v1: one agent.** The scored results are from local mode: a laptop with simulated services.
> One scenario has also been investigated [live on AWS Lambda](#first-live-aws-run), once.
> NightWatch never carries out a fix. This README only reports numbers measured on the
> chaos-lab scenarios in `chaos/`; what is not built is in the [Roadmap](#roadmap).

## What v1 does
- One agent with three read-only tools, with hard limits on calls, tokens and time.
- Ten repeatable failures, each with its true cause written down first. Some are AI-specific:
  model provider outage, oversized model context, prompt regression.
- An [evidence checker](docs/evals-and-guardrails.md#the-evidence-checker): cited ids and
  claimed setting changes are verified against the data, and a report with an unverified claim
  does not count as correct.
- Each report must name another cause it ruled out.
- A full transcript of every investigation, and a script that turns one into an HTML page.

## Architecture
```mermaid
flowchart LR
    subgraph lab["Chaos lab (laptop)"]
        S[supportloop stand-in] --> T[transactions]
    end
    S --> D[(logs and deploys)]
    T --> D
    D --> F["Telemetry: hides the lab,<br/>masks secrets"]
    A([alert]) --> N["Investigator agent<br/>(Google ADK, one model)"]
    F -->|"get_logs, get_metric, get_deploys"| N
    N -->|submit_report| C["Evidence checker<br/>(plain code)"]
    F --> C
    C --> R[incident report and flags]
    N --> X[(transcript)]
    R --> H([a person decides])
    R --> E["evals: scored against<br/>the written answer"]
```
The model sees data only through `Telemetry`. It has no tool that changes anything.

## Try it locally (free: uses a fake model)
```bash
uv venv .venv && source .venv/bin/activate
uv pip install -e ".[dev,groq,transactions,supportloop]"
pytest                      # about 3 minutes: it starts the real services
python -m evals.runner      # ten failures, investigated and scored
python scripts/report_page.py evals/results/<time>/tx-bad-currency.transcript.jsonl
```
The fake model is a few fixed rules. Its scores test the machinery and are **not results**.

More: [chaos lab](chaos/README.md), [agent](docs/agent.md), [evals](evals/README.md),
[telemetry](docs/telemetry.md), [language model setting](docs/llm.md), [AWS deploy guide](docs/aws.md).

## Layout
| Folder | What's in it |
|---|---|
| `services/` | The apps being watched: SupportLoop (a banking support chatbot) and a small `transactions` API |
| `nightwatch/` | The agent, its tools, telemetry and the evidence checker |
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

## Known limitations
- On AWS only `tx-memory-leak` has been investigated, once, and only for `transactions`. The
  other scenarios, including all that need a deploy or `supportloop`, have not run there.
  Amazon Bedrock is not supported.
- On AWS, `tx-pool-too-small` is staged: every request makes 8 queries at once, because one
  Lambda copy serves one request at a time.
- `transactions` is a demo service: made-up banking data, a simulated "database" and no login.
- `supportloop` takes the customer id from the request; a real bank would take it from the
  login.
- `supportloop`'s signed calls to the private `transactions` service are tested with a stand-in
  for Google's token. They have not run on Cloud Run.
- Runtime chaos switches change one instance only, so the service must run with at most one
  instance during chaos tests.
- `supportloop` is currently a stand-in, not the real SupportLoop: word-matching search,
  made-up bank articles and a fake model with invented prices. Its token, cost and latency numbers are simulated.
- The `gcp` telemetry backend is tested against fakes only. It has not yet read a real
  project.
- In `gcp` mode, Cloud Run's own request counts include health checks and the few calls that
  flip failure switches. The calls' log lines are hidden; the numbers cannot be separated.
- The chaos failures are simpler and cleaner than real production failures. Each breaks one
  thing, the traffic is small and the healthy period is moved into the past by the runner.
- Ten scenarios is a small set, and they were written by the same author as the agent.
- **Guardrail fixes are measured on the same development scenarios** that prompted them. There
  is no held-out set, so improvement here would not show they generalise.
- Only one real model has run (Groq).
- The checker verifies that cited evidence exists and that claimed setting changes are true,
  **not that the evidence supports the conclusion**. Taking a symptom for the cause passes.
- **The checker does not read the model's thinking**, only its report. A false statement made
  while reasoning is not seen.
- The checker's text check goes by wording and has
  [blind spots](docs/evals-and-guardrails.md#known-limitations-blind-spots).
- **Clock jumps on WSL can corrupt lab data.** Local runs with a jump or a clearly wrong
  request count are now left unscored. A slow drift without a step is not noticed.
- Secrets are masked in logs by their shape; one with no known shape and nothing naming it
  gets through.
- Nothing defends against instructions planted in logs beyond labelling log text as untrusted.
- The agent does not say "not sure" below a confidence level.

## Roadmap
Not built.

**Investigation**
- The several agents run in one process. A2A between separate services is not done.
- Compare single and multi-agent on a real model (built, not yet measured).
- A confidence threshold with "not sure, here is what I checked", and a calibration chart.
- AI health checks: grounding, cost spikes, slow model, retrieval drop.
- Memory of past incidents.
- A cheaper model for sorting logs, a stronger one for the conclusion.
- 25-30 scenarios, with a held-out set written by someone who has not seen the fixes.

**Acting and safety**
- A remediation server with an allow-list (rollback, scale up) and human approval.
- Defences against instructions planted in logs, with scenarios that plant them.
- The fix proposed as a GitHub pull request.
- A web page with an approve or reject button.

**Cloud**
- Run and score all the scenarios on AWS ([deploy guide](docs/aws.md)).
- The real SupportLoop in place of the stand-in. **Before that**, choose a model provider for
  NightWatch other than Groq, which SupportLoop uses ([details](docs/llm.md)).
