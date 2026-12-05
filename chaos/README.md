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

A local run is also not scored if:
- **this machine's clock jumped** while it ran (more than 0.05 s). The two halves are told
  apart by time, so a jump mixes them up. It happened on WSL on 2026-12-05;
- **a half has clearly the wrong number of requests** (more than 10% off what was sent;
  `transactions` may also show the calls `supportloop` made to it).

Both are lab checks only; the agent is not involved. They are not applied to cloud runs, and a
slow drift of the clock without a step is not noticed.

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

## Against AWS Lambda (`--aws`)
Only `tx-memory-leak` has been run against a real deployment, once (2026-12-05).

```bash
export AWS_REGION=ap-southeast-2
export AWS_PROFILE=nightwatch-investigator     # reads logs, metrics and versions
export NIGHTWATCH_LAB_PROFILE=nightwatch-lab   # sends traffic (see infra/aws/README.md)
export TRANSACTIONS_URL=https://<id>.lambda-url.ap-southeast-2.on.aws
read -rs TRANSACTIONS_ADMIN_TOKEN; export TRANSACTIONS_ADMIN_TOKEN
python -m chaos.runner --aws tx-memory-leak
```
Add `SUPPORTLOOP_URL` and `SUPPORTLOOP_ADMIN_TOKEN` for supportloop.

**Deploys stay manual.** When a scenario needs one, the runner says what to change, waits for
Enter, checks that the live version has exactly that change and nothing else, and at the end
asks you to point `live` back. Publishing starts from the unpublished `$LATEST` settings,
which still hold your last change, so set every setting each time.

**What the functions need** (the runner refuses to start without the first four):

| Setting | transactions | supportloop |
|---|---|---|
| `QUERIES_PER_REQUEST` | `8` | |
| `MEMORY_WARN_MB` | `150` | |
| `RUNTIME_FLAGS_PARAMETER` (for switch scenarios) | `/transactions/runtime-flags` | `/supportloop/runtime-flags` |
| `ADMIN_TOKEN_PARAMETER`, never a plain `ADMIN_TOKEN` | `/transactions/admin-token` | `/supportloop/admin-token` |
| Function memory | 512 MB | 512 MB |

**How Lambda differs, and what the runner does about it**
- One copy serves one request at a time, and copies come and go. Switches are therefore kept
  in Parameter Store and read by every copy at most every 5 seconds.
- Your account runs at most 10 copies, so traffic is 4 + 2 requests at once.
- `tx-unbounded-cache` and `tx-memory-leak` send only transactions traffic, one request at a
  time. Lambda does not promise these reach the same copy.
- Before each measured phase it warms up and waits 90 seconds, to keep cold starts of the
  warm-up out of the numbers. A cold start in the traffic itself is still measured.

| Scenario | On Lambda | Needs |
|---|---|---|
| `tx-pool-too-small` | **staged on AWS** (see below) | a deploy by hand |
| `tx-query-timeout`, `tx-bad-currency`, `sl-context-too-big`, `sl-prompt-regression` | same failure | a deploy by hand |
| `tx-unbounded-cache` | one-at-a-time traffic | a deploy by hand |
| `tx-slow-database`, `sl-provider-outage` | shared switch | a harmless deploy by hand |
| `tx-memory-leak`, `sl-dependency-down` | shared switch | nothing by hand |

**`tx-pool-too-small` is staged on AWS.** With one request per copy, nothing would ever wait
for the pool. So on AWS every request makes 8 queries at once, in the healthy version too:
only the pool size differs. A real service on Lambda would see this only if its requests fan
out like that. Report its results with this note.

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
