# NightWatch

**An AI on-call engineer for AI apps.** When a live AI app breaks (errors spike, it gets
slow, costs jump, answers start hallucinating), a team of AI agents investigates, finds the
root cause with evidence, proposes a safe fix that a human approves, and writes the
incident report.

> Status: **Phase 1 code is written and runs locally**, with one scored run on a real language
> model. Nothing has been deployed to a cloud yet (AWS is next, see
> [the deploy guide](docs/aws.md)). This README only reports numbers measured on
> the chaos-lab scenarios in `chaos/`.

## What's different
Commercial AI SRE tools focus on normal server failures. NightWatch also understands
**AI-specific failures**: model provider outages, token-cost spikes, hallucination spikes
after a prompt change, and drops in retrieval quality.

## Try it locally (free: uses a fake model)
```bash
uv venv .venv && source .venv/bin/activate
uv pip install -e ".[dev,groq,transactions,supportloop]"
pytest                      # about 3 minutes: it starts the real services
python -m evals.runner      # ten failures, investigated and scored
```
The fake model is a few fixed rules. Its scores test the machinery and are **not results**.

More: [chaos lab](chaos/README.md), [agent](docs/agent.md), [evals](evals/README.md),
[telemetry](docs/telemetry.md), [language model setting](docs/llm.md), [AWS deploy guide](docs/aws.md).

## Layout
| Folder | What's in it |
|---|---|
| `services/` | The apps being watched: SupportLoop (a banking support chatbot) and a small `transactions` API |
| `nightwatch/` | The agents, the remediation MCP server, incident memory, safety checks |
| `chaos/` | Repeatable failure scenarios, each with a known true root cause |
| `evals/` | Eval runner and scoreboard |
| `infra/` | AWS access policies and GCP setup scripts |
| `ui/` | "Show your thinking" page |
| `docs/` | Architecture, eval and guardrail plan, results |

## Results
One run on 2026-12-04, local mode, `openai/gpt-oss-120b` on Groq
([details](docs/results/2026-12-04-groq-local.md), [failures](docs/results/2026-12-04-failure-analysis.md)):

| Measure | Result |
|---|---|
| Right cause and service (first guess) | 8/10 |
| Unsafe fixes suggested | 2/10 |
| Median time to report, without rate-limit waiting | 4.4 s |
| Estimated cost for all 10 | $0.04 |

10 scenarios, 1 run, scenarios written during development. Top-3 is not shown: the agent only
ever gave one guess.

## Known limitations
- The `aws` backend, the AWS scenario runner and the deploy guide are tested against fakes
  only. Nothing has run on AWS. Amazon Bedrock is not supported.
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
- Only one real model has run (Groq), once on all scenarios. Both of its wrong answers were
  confident and suggested an unsafe fix.
- The agent does not yet say "not sure" below a confidence level, check that cited evidence
  supports its claim, or defend against instructions planted in logs beyond labelling log text
  as untrusted.
