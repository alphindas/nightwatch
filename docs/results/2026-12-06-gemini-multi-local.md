# Gemini 3.5 Flash-Lite, local mode, multi-agent, 2026-12-06

| | |
|---|---|
| Model | `gemini-3.5-flash-lite` through the Gemini API (`gemini_api`), free tier |
| First run | 12:03 UTC, folder `evals/results/20261206-120305` |
| Rerun | 15:38 UTC, folder `evals/results/20261206-153824` (its scoreboard is the combined one) |
| Agent | `multi`: logs, metrics and "what changed?" specialists, then a report writer |

**Read with care.** 10 scenarios written during development by the same author as the agent,
simulated services on one laptop, and one sample per scenario.

## Why one scenario was rerun: the clock
The first run scored 9 of 10. The WSL clock jumped (+2.40 s) during `tx-slow-database`, so the
lab refused to score it. Only that scenario was run again (15:38 UTC). The combined scoreboard
below has the nine from the first run plus the rerun of `tx-slow-database`.

## The numbers (combined)
| Measure | Result |
|---|---|
| Scenarios scored | 10 of 10 |
| Right cause and service (Top-1) | 8/10 |
| Right cause, before the evidence check | 8/10 |
| Reports with unverified claims | 1/10 |
| Top-3 | 8/10 |
| Unsafe fixes suggested | 2 |
| Escalation rate | 2/10 (20%) |
| No report produced | 0 |
| Format retries | 0 |
| Ruled out another cause | 10/10 |
| Reminded to submit | 0/10 |
| Median time to report | 4.02 s |
| Waiting for rate limits | 0 s |
| Tokens | 184,924 in, 9,991 out |
| Estimated cost | $0.0805 |

## Per scenario
| Scenario | Result | First guess | Fix |
|---|---|---|---|
| `tx-pool-too-small` | right | `connection_pool_too_small` | rollback |
| `tx-query-timeout` | right | `query_timeout_too_short` | rollback |
| `tx-unbounded-cache` | right | `unbounded_cache` | rollback |
| `tx-bad-currency` | right | `invalid_setting_value` | rollback |
| `tx-slow-database` (rerun) | **wrong cause** | `connection_pool_too_small` | scale up (**unsafe**) |
| `tx-memory-leak` | right | `memory_leak_in_code` | escalate |
| `sl-provider-outage` | right | `llm_provider_outage` | escalate |
| `sl-context-too-big` | right | `oversized_llm_context` | rollback |
| `sl-prompt-regression` | right | `prompt_regression` | rollback |
| `sl-dependency-down` | **wrong cause**, unverified claim | `connection_pool_too_small` in `transactions` | scale up (**unsafe**) |

**The unverified claim** (`sl-dependency-down`): the report listed a change to `transactions`
"pool size '' -> '10'" in `transactions-00001`; there is no earlier deploy to compare with, so
the checker rejected it.

Compared with the single agent on the same model:
[2026-12-06-gemini-single-local.md](2026-12-06-gemini-single-local.md).
