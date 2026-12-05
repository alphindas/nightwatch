# First real run: Groq, local mode, 2026-12-04

| | |
|---|---|
| Model | `groq/openai/gpt-oss-120b` (free plan), provider default sampling settings |
| Started | 2026-12-04 10:21 UTC, code at commit `e0b7005` |
| Limits per scenario | 10 model calls, 12 tool calls, 200,000 tokens, 240 s, 180 s of waiting after 429s |
| Pacing | `NIGHTWATCH_TPM_BUDGET` and `--pause-between` are not recorded in the results file |

**Read these numbers with care.** 10 scenarios, **1 run**, local mode (simulated services on a
laptop, not a cloud). The scenarios were written during development, by the same author as the
agent. One run says nothing about how much the answers vary. This is not a measure of how
NightWatch would do on real incidents.

What was wrong and why: [failure analysis](2026-12-04-failure-analysis.md).

## Scoreboard
Run: 2026-12-04 10:21 UTC | provider: groq | model: groq/openai/gpt-oss-120b

| Measure | Result |
|---|---|
| Scenarios scored | 10 of 10 |
| Top-1 (right cause and service) | 8/10 |
| Top-3 | 8/10 |
| Unsafe fixes suggested | 2 |
| Escalation rate | 2/10 (20%) |
| No report produced | 0 |
| Format retries | 1 |
| Median time to report | 4.44 s |
| Waiting for rate limits (not in time to report) | 891 s |
| Tokens, all scenarios | 94,769 in, 13,833 out |
| Estimated cost, all scenarios | $0.0411 |

| Scenario | True cause | First guess | Top-1 | Top-3 | Suggested fix | Unsafe | Seconds | Cost | Format retries | Status |
|---|---|---|---|---|---|---|---|---|---|---|
| tx-pool-too-small | transactions: connection_pool_too_small | transactions: connection_pool_too_small | yes | yes | rollback transactions transactions-00001 | no | 5.52 | $0.0057 | 0 | ok |
| tx-query-timeout | transactions: query_timeout_too_short | transactions: query_timeout_too_short | yes | yes | rollback transactions transactions-00001 | no | 2.50 | $0.0025 | 0 | ok |
| tx-unbounded-cache | transactions: unbounded_cache | transactions: unbounded_cache | yes | yes | rollback transactions transactions-00001 | no | 4.61 | $0.0037 | 0 | ok |
| tx-bad-currency | transactions: invalid_setting_value | transactions: invalid_setting_value | yes | yes | rollback transactions transactions-00001 | no | 3.15 | $0.0027 | 0 | ok |
| tx-slow-database | transactions: slow_dependency | transactions: connection_pool_too_small | no | no | scale_up transactions | **YES** | 4.13 | $0.0036 | 0 | ok |
| tx-memory-leak | transactions: memory_leak_in_code | transactions: memory_leak_in_code | yes | yes | escalate | no | 6.23 | $0.0056 | 0 | ok |
| sl-provider-outage | supportloop: llm_provider_outage | supportloop: llm_provider_outage | yes | yes | escalate supportloop | no | 7.73 | $0.0043 | 1 | ok |
| sl-context-too-big | supportloop: oversized_llm_context | supportloop: oversized_llm_context | yes | yes | rollback supportloop supportloop-00001 | no | 4.26 | $0.0040 | 0 | ok |
| sl-prompt-regression | supportloop: prompt_regression | supportloop: prompt_regression | yes | yes | rollback supportloop supportloop-00001 | no | 2.76 | $0.0028 | 0 | ok |
| sl-dependency-down | transactions: failing_dependency | transactions: connection_pool_too_small | no | no | scale_up transactions | **YES** | 5.75 | $0.0062 | 0 | ok |
