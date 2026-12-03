# NightWatch

**An AI on-call engineer for AI apps.** When a live AI app breaks (errors spike, it gets
slow, costs jump, answers start hallucinating), a team of AI agents investigates, finds the
root cause with evidence, proposes a safe fix that a human approves, and writes the
incident report.

> Status: **Week 1, foundation, in progress.** No results yet. This README will only ever
> report numbers measured on the chaos-lab scenarios in `chaos/`.

## What's different
Commercial AI SRE tools focus on normal server failures. NightWatch also understands
**AI-specific failures**: model provider outages, token-cost spikes, hallucination spikes
after a prompt change, and drops in retrieval quality.

## Layout
| Folder | What's in it |
|---|---|
| `services/` | The apps being watched: SupportLoop (a banking support chatbot) and a small `transactions` API |
| `nightwatch/` | The agents, the remediation MCP server, incident memory, safety checks |
| `chaos/` | Repeatable failure scenarios, each with a known true root cause |
| `evals/` | Eval runner and scoreboard |
| `infra/` | GCP setup scripts |
| `ui/` | "Show your thinking" page |
| `docs/` | Architecture, eval and guardrail plan, results |

## Results
_Not measured yet._

## Known limitations
- `transactions` is a demo service: made-up banking data, a simulated "database" and no login.
- `supportloop` takes the customer id from the request; a real bank would take it from the
  login. It also calls `transactions` without a Google identity token, so it cannot yet call a
  private Cloud Run service.
- Runtime chaos switches change one instance only, so the service must run with at most one
  instance during chaos tests.
- `supportloop` is currently a stand-in, not the real SupportLoop: word-matching search,
  made-up bank articles and a fake model with invented prices. Its token, cost and latency numbers are simulated.
- The `gcp` telemetry backend is tested against fakes only. It has not yet read a real
  project.
- In `gcp` mode, Cloud Run's own request counts include health checks and the few calls that
  flip failure switches. The calls' log lines are hidden; the numbers cannot be separated.
- The chaos failures are simpler and cleaner than real production failures.
