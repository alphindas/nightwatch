# transactions service

A small banking API that NightWatch watches: a customer's recent transactions and the status
of a transfer. **All data is made up** (`data.py`) and there is no login.

| Call | Answer |
|---|---|
| `GET /customers/{customer_id}/transactions` | recent transactions (`cust-001` to `cust-003`) |
| `GET /transfers/{transfer_id}` | status of one transfer (`TRF-1001` to `TRF-1003`) |

## Run it locally (from the repo root)
```bash
uv venv .venv                                        # first time only
source .venv/bin/activate
uv pip install -e ".[dev,transactions,supportloop]"  # first time only
ADMIN_TOKEN=local-test uvicorn services.transactions.main:app --port 8080 --no-access-log
```
In a second terminal:
```bash
curl localhost:8080/customers/cust-001/transactions
curl localhost:8080/transfers/TRF-1001
```
Logs record the route pattern (`/transfers/{transfer_id}`), never the real id.

## Failures
There are two kinds, so that "roll back" is not always the right answer.

### Caused by a deploy: an ordinary setting with a bad value
| Failure | Setting | Healthy default | What the logs show |
|---|---|---|---|
| Slow | `DB_POOL_SIZE=1` | 10 | `waited for a database connection` (only with concurrent requests) |
| Errors | `DB_TIMEOUT_MS=50` | 5000 | `database query timed out`, status 503 (most requests, not all) |
| Memory leak | `QUERY_CACHE_MAX_ENTRIES=0` (no limit) | 50 | rising `memory_mb`, `high memory usage` |
| Bad config | `DEFAULT_CURRENCY=INRR` | INR | `unsupported currency`, status 500 on transaction lists |

The `service started` log line records the values of these four settings.

### With no deploy: switches changed while running
| Failure | Switch | What the logs show |
|---|---|---|
| Slow | `{"slow_ms": 2000}` | `slow database query`, high `latency_ms` |
| Errors | `{"error_rate": 0.5}` | `database connection failed`, status 503 |
| Memory leak | `{"leak_kb": 1024}` | rising `memory_mb`, `high memory usage` |

These need `ADMIN_TOKEN`; without it the endpoint returns 404.
```bash
curl -X POST localhost:8080/admin/chaos -H 'X-Chaos-Token: local-test' \
  -H 'Content-Type: application/json' -d '{"error_rate": 0.5}'
curl -X DELETE localhost:8080/admin/chaos -H 'X-Chaos-Token: local-test'   # back to normal
```
Failures only show when lookups arrive.

### Settings used on AWS
| Setting | Meaning |
|---|---|
| `QUERIES_PER_REQUEST` | queries each request makes at once. 1 by default; 8 on AWS, which stages `DB_POOL_SIZE=1` (see [chaos](../../chaos/README.md)) |
| `ADMIN_TOKEN_PARAMETER` | Parameter Store entry holding the admin password |
| `RUNTIME_FLAGS_PARAMETER` | Parameter Store entry through which all copies share the switches |

The function's role needs `ssm:GetParameter` on both and `ssm:PutParameter` on the second
only. NightWatch's role must get neither: the switches would tell it the answer.

The image carries the AWS Lambda Web Adapter (1.1.0), which does nothing outside Lambda.

## Names in Google Cloud
| Thing | Name |
|---|---|
| Cloud Run service | `transactions` |
| Runtime service account | `transactions-runtime` |
| Secret that holds `ADMIN_TOKEN` | `transactions-admin-token` |

The service is **private**: deploy it with `--no-allow-unauthenticated`. Callers need
`roles/run.invoker` on it and a Google ID token (see the
[supportloop README](../supportloop/README.md)).

On Cloud Run, run it with at most one instance, because a switch only changes the instance
that receives it.

## Rule for NightWatch: do not let it see the answer
The app's own logs never mention chaos, and no service setting is named after it. The
telemetry layer also removes calls to `/admin/chaos` from Cloud Run's request logs.
