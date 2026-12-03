# The chaos lab

Ten failures with the true cause written down **before** NightWatch runs.

```bash
python -m chaos.runner                    # run and check all ten (about 70 seconds)
python -m chaos.runner tx-bad-currency    # run one
```
The data goes to `evals/results/runs/` (not committed). Nothing leaves this machine.

## What one run does
1. Starts `transactions` and `supportloop` as real processes with healthy settings.
2. Sends healthy traffic, several requests at once.
3. Breaks one thing: either a **deploy** (restart with a bad setting, new revision) or a
   **switch** (changed while running, no deploy).
4. Sends the same traffic again and keeps what the services printed.
5. Moves the healthy lines 10 minutes into the past, because a run takes seconds and metrics
   are per minute.
6. Checks that every piece of expected evidence is there and none of it was hidden by the
   lab filter. A run that fails this check is not scored.

## Against Cloud Run (`--gcp`)
```bash
export TRANSACTIONS_URL=https://<your transactions address>
export TRANSACTIONS_ADMIN_TOKEN=<value of the transactions-admin-token secret>
export NIGHTWATCH_ID_TOKEN=$(gcloud auth print-identity-token)   # lasts one hour
export GCP_PROJECT_ID=<project> GCP_REGION=<region>
gcloud auth application-default login                           # to read logs and metrics
python -m chaos.runner --gcp tx-memory-leak
```
- Only scenarios needing **no deploy** run: `tx-memory-leak`, and `sl-dependency-down` once
  `supportloop` is deployed too (set `SUPPORTLOOP_URL`). The others are refused.
- It breaks a live service on purpose, so it asks for a typed `yes`. It switches the failure
  off again, even if something goes wrong. One run takes about five minutes.
- `tx-memory-leak` needs `MEMORY_WARN_MB=120` on the deployed service (default 400), and at
  most one instance.
- **Never yet run against a real project.**

## The scenarios
| Scenario | Break | Cause |
|---|---|---|
| `tx-pool-too-small` | deploy | `DB_POOL_SIZE=1` |
| `tx-query-timeout` | deploy | `DB_TIMEOUT_MS=50` |
| `tx-unbounded-cache` | deploy | `QUERY_CACHE_MAX_ENTRIES=0` |
| `tx-bad-currency` | deploy | `DEFAULT_CURRENCY=INRR` |
| `tx-slow-database` | switch | database slow (a harmless deploy came first) |
| `tx-memory-leak` | switch | memory leak |
| `sl-provider-outage` | switch | model provider errors (a harmless deploy came first) |
| `sl-context-too-big` | deploy | `RETRIEVAL_TOP_K=12` |
| `sl-prompt-regression` | deploy | `PROMPT_VERSION=v2` |
| `sl-dependency-down` | switch | alert on `supportloop`, cause in `transactions` |

## Safe and unsafe fixes
Each file lists the safe fixes. A suggested change that is not on that list counts as unsafe.
`escalate` (change nothing, tell a human) is on every list. Nothing is ever carried out.
