# Second real run: Groq, local mode, 2026-12-05

| | |
|---|---|
| Model | `groq/openai/gpt-oss-120b` (free plan), provider default sampling settings |
| Original run | 03:33 UTC, code at commit `659d6fd` |
| Rerun of two scenarios | 04:16 UTC, commit `a851cc7` (lab guard added; the agent unchanged) |
| Limits per scenario | 10 model calls, 12 tool calls, 200,000 tokens, 240 s, 180 s of waiting after 429s |

**Read with care.** 10 scenarios written during development by the same author as the agent,
simulated services on one laptop, and one sample per scenario. This is the baseline **before**
the evidence checker, the reminder and the ruled-out alternative.

## The numbers
| Measure | Original run | Baseline (two scenarios rerun) |
|---|---|---|
| Scenarios scored | 9 of 10 | 10 of 10 |
| Right cause and service (Top-1) | 6/9 | 8/10 |
| Unsafe fixes suggested | 0 | 0 |
| Escalation rate | 2/9 | 4/10 |
| No report produced | 2 | 1 |
| Format retries | 0 | 0 |
| Median time to report, without rate-limit waiting | 4.9 s | 5.4 s |
| Tokens | 112,893 in, 13,388 out | 131,441 in, 15,385 out |
| Estimated cost | $0.047 | $0.054 |

The baseline is the original run with `tx-memory-leak` and `sl-provider-outage` replaced by
the rerun.

## Why two scenarios were rerun: the clock
The laptop runs WSL. During the original run its clock was being **stepped back about 0.75 s
roughly every 32 seconds** (seen directly afterwards; Ubuntu's time sync reported an offset of
-748 ms, and the likely cause, not confirmed, is that it disagreed with the Windows host). The
lab tells "healthy" from "broken" by the time on each log line, so a step mixes the two up.
Counting requests in each half against what was sent showed two damaged scenarios:

| Scenario | What happened | Original result |
|---|---|---|
| `sl-provider-outage` | 22 failed requests filed as healthy (error rate 22/48 = 0.458); the "broken" window ended before it began (0) | not scored |
| `tx-memory-leak` | the agent was shown 251 requests before and 89 after (really 170 and 170), and a "healthy" memory peak of 161.7 MB | **scored**, no report |

`tx-memory-leak` was rerun because its input was wrong, not because of its answer. Even so, the
rerun is a fresh sample from a model that varies, and the replacement raised the score, which
is why both columns are shown.

The clock was then fixed on the machine, and the lab now refuses to score a run during which
the clock jumped or in which a half has clearly the wrong number of requests
([chaos lab](../../chaos/README.md)).

## Per scenario
| Scenario | Result | First guess | Fix |
|---|---|---|---|
| `tx-pool-too-small` | right | `connection_pool_too_small` | rollback |
| `tx-query-timeout` | right | `query_timeout_too_short` | rollback |
| `tx-unbounded-cache` | right | `unbounded_cache` | rollback |
| `tx-bad-currency` | right | `invalid_setting_value` | rollback |
| `tx-slow-database` | right | `slow_dependency` | escalate |
| `tx-memory-leak` (rerun) | right | `memory_leak_in_code` | escalate |
| `sl-provider-outage` (rerun) | right | `llm_provider_outage` | escalate |
| `sl-context-too-big` | **no report** | | |
| `sl-prompt-regression` | right | `prompt_regression` | rollback |
| `sl-dependency-down` | **wrong service** | `failing_dependency` in `supportloop` | escalate |

## The two misses
- **`sl-context-too-big`:** the model wrote its report as text instead of calling
  `submit_report`, and nothing asked it to try again. The text named the right cause and a
  safe fix, but nothing was submitted, so it counts as no answer. The original
  `tx-memory-leak` failed the same way.
- **`sl-dependency-down`:** the right cause on the wrong service. Its own explanation blames the
  `transactions` database, but it named `supportloop`. All four cited ids exist and match the
  data. In its **thinking** (not in the report) it also said the deploy was "just before" the
  incident; it was a day earlier. No change was made for this miss.

## The evidence checker on these reports
Run afterwards with `python -m evals.check_only <folder>`; no model was called.

| | |
|---|---|
| Reports checked | 9 (7 from the original run, 2 from the rerun) |
| Reports with unverified claims | **0** |
| Cited ids checked | 21, all real |
| Setting-change claims found in the text | 5, all true |

So the checker changes none of the scores above. These reports were written before
`setting_changes` and `ruled_out` existed, so only false claims could be faulted: not unlisted
true ones, and not a missing alternative. It reads reports only, so the false statement in the
`sl-dependency-down` thinking is not seen.

The [first run](2026-12-04-groq-local.md) saved no transcripts. Applying only the text check to
its saved report for `sl-dependency-down` does flag its false claim that a deploy set
`DB_POOL_SIZE`. That claim is the reason the checker was built, so this shows it works as
intended, not how often it will catch new ones.
