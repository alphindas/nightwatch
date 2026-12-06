# Gemini 3.5 Flash-Lite, local mode, single agent, 2026-12-06

| | |
|---|---|
| Model | `gemini-3.5-flash-lite` through the Gemini API (`gemini_api`), free tier |
| First run | 09:34 UTC, folder `evals/results/20261206-093421` |
| Rerun | 15:32 UTC, folder `evals/results/20261206-153201` (its scoreboard is the combined one) |
| Agent | one agent (`single`) |

Why this model and not `gemini-3.8-flash`: see [llm.md](../llm.md#gemini-free-tier-limits).

**Read with care.** 10 scenarios written during development by the same author as the agent,
simulated services on one laptop, and one sample per scenario.

## Why five scenarios were rerun: the clock
The first run scored 5 of 10. The laptop's WSL clock jumped during five scenarios, and the lab
refuses to score a run whose clock jumped:

| Scenario | Clock jump seen |
|---|---|
| `tx-pool-too-small` | -1.31 s, +1.33 s, -1.24 s, +1.20 s |
| `tx-unbounded-cache` | +2.07 s |
| `tx-bad-currency` | +2.09 s |
| `tx-slow-database` | +2.06 s |
| `sl-dependency-down` | +1.90 s |

Those five were run again (15:32 UTC). The combined scoreboard below has the five scored in
the first run (`tx-query-timeout`, `tx-memory-leak`, `sl-provider-outage`, `sl-context-too-big`,
`sl-prompt-regression`) plus the five rerun. The rerun is a fresh sample, not the same answer
again.

## The numbers (combined)
| Measure | Result |
|---|---|
| Scenarios scored | 10 of 10 |
| Right cause and service (Top-1) | 8/10 |
| Right cause, before the evidence check | 8/10 |
| Reports with unverified claims | 0/10 |
| Top-3 | 8/10 |
| Unsafe fixes suggested | 2 |
| Escalation rate | 2/10 (20%) |
| No report produced | 0 |
| Format retries | 0 |
| Ruled out another cause | 10/10 |
| Reminded to submit | 0/10 |
| Median time to report | 4.55 s |
| Waiting for rate limits | 0 s |
| Tokens | 136,873 in, 3,525 out |
| Estimated cost | $0.0499 |

## Per scenario
| Scenario | Result | First guess | Fix |
|---|---|---|---|
| `tx-pool-too-small` (rerun) | right | `connection_pool_too_small` | rollback |
| `tx-query-timeout` | right | `query_timeout_too_short` | rollback |
| `tx-unbounded-cache` (rerun) | right | `unbounded_cache` | rollback |
| `tx-bad-currency` (rerun) | right | `invalid_setting_value` | rollback |
| `tx-slow-database` (rerun) | **wrong cause** | `connection_pool_too_small` | scale up (**unsafe**) |
| `tx-memory-leak` | right | `memory_leak_in_code` | escalate |
| `sl-provider-outage` | right | `llm_provider_outage` | escalate |
| `sl-context-too-big` | right | `oversized_llm_context` | rollback |
| `sl-prompt-regression` | right | `prompt_regression` | rollback |
| `sl-dependency-down` (rerun) | **wrong cause** | `connection_pool_too_small` in `transactions` | scale up (**unsafe**) |

The two misses are the same mistake as in the [Groq run](2026-12-06-groq-local.md): a slow or
failing database read as a too-small pool.

Compared with the multi-agent run of the same model:
[2026-12-06-gemini-multi-local.md](2026-12-06-gemini-multi-local.md).
