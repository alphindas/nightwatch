# Third real run: Groq, local mode, single agent, 2026-12-06

| | |
|---|---|
| Model | `groq/openai/gpt-oss-120b` (free plan), provider default sampling settings |
| Run | 05:29 UTC, one agent (`single`), folder `evals/results/20261206-052905` (not in git) |
| Code | the version with the evidence checker, the reminder and the ruled-out alternative |

**Read with care.** 10 scenarios written during development by the same author as the agent,
simulated services on one laptop, and one sample per scenario. This is the first Groq run
**after** the evidence checker, the reminder and the ruled-out alternative were added. The
earlier Groq runs are [4 December](2026-12-04-groq-local.md) and
[5 December](2026-12-05-groq-local.md).

## The numbers
| Measure | Result |
|---|---|
| Scenarios scored | 10 of 10 |
| Right cause and service (Top-1) | 8/10 |
| Right cause, before the evidence check | 8/10 |
| Reports with unverified claims | 1/10 |
| Top-3 | 8/10 |
| Unsafe fixes suggested | 1 |
| Escalation rate | 3/10 (30%) |
| No report produced | 0 |
| Format retries | 0 |
| Ruled out another cause | 10/10 |
| Reminded to submit | 0/10 |
| Median time to report, without rate-limit waiting | 4.88 s |
| Waiting for rate limits (not in time to report) | 1317 s |
| Tokens | 144,131 in, 18,192 out |
| Estimated cost | $0.0605 |

No scenario was hit by a clock jump in this run: the scoreboard lists no problem, so nothing
was rerun.

## Per scenario
| Scenario | Result | First guess | Fix |
|---|---|---|---|
| `tx-pool-too-small` | right | `connection_pool_too_small` | rollback |
| `tx-query-timeout` | right | `query_timeout_too_short` | rollback |
| `tx-unbounded-cache` | right | `unbounded_cache` | rollback |
| `tx-bad-currency` | right | `invalid_setting_value` | rollback |
| `tx-slow-database` | **wrong cause** | `connection_pool_too_small` | scale up (**unsafe**) |
| `tx-memory-leak` | right | `memory_leak_in_code` | escalate |
| `sl-provider-outage` | right | `llm_provider_outage` | escalate |
| `sl-context-too-big` | right | `oversized_llm_context` | rollback |
| `sl-prompt-regression` | right | `prompt_regression` | rollback |
| `sl-dependency-down` | **wrong cause**, unverified claims | `connection_pool_too_small` in `transactions` | escalate |

## The two misses
- **`tx-slow-database`:** blamed `connection_pool_too_small` instead of `slow_dependency`, and
  suggested scaling up, which the scenario counts as unsafe.
- **`sl-dependency-down`:** right service, wrong cause (`connection_pool_too_small` instead of
  `failing_dependency`). The checker caught two unverified claims: that `DB_POOL_SIZE` was
  changed from "unknown" to "10", and that a deploy changed it. No deploy did.

Both misses are the same mistake: a slow or failing database read as a too-small pool. See
[known weaknesses](../../README.md#known-limitations).

## Compared with 5 December
Same model and scenarios, but different code, and one sample each, so this is not a trend.

| Measure | 5 Dec, two rerun | 6 Dec |
|---|---|---|
| Right cause and service | 8/10 | 8/10 |
| Unsafe fixes suggested | 0 | 1 |
| Escalated | 4/10 | 3/10 |
| No report produced | 1 | 0 |

`tx-slow-database` was right on 5 December and wrong on 6 December. `sl-dependency-down` was
wrong on both days, differently.
